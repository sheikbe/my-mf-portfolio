from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from pyxirr import xirr

from src import analytics
from src.models import CashFlow, FundDetails, Holding, Portfolio, Sip
from src.providers.csv_provider import CSVPortfolioProvider

SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "sample_holdings.csv"


def holding(code: str, category: str, invested: float, current: float, **kw) -> Holding:
    return Holding(
        code=code,
        category=category,
        invested_value=invested,
        current_value=current,
        fund_details=FundDetails(
            code=code,
            name=kw.pop("name", code),
            fund_name=kw.pop("amc", None),
            returns=kw.pop("returns", None),
        ),
        **kw,
    )


@pytest.fixture
def holdings() -> list[Holding]:
    return [
        holding(
            "A",
            "Equity",
            1000,
            1500,
            amc="AMC1",
            direct_plan=True,
            returns={"year_1": 12.0, "year_3": "15.5", "date": "2026-10-09"},
        ),
        holding("A", "Equity", 500, 500, amc="AMC1", direct_plan=True, folio_number="F2"),
        holding("B", "Debt", 1000, 1000, amc="AMC2"),
        holding("C", "Hybrid", 1000, 0, amc="AMC2", direct_plan=True),
        holding("D", "Solution Oriented", 0, 1000),
    ]


def test_totals_and_absolute_return(holdings: list[Holding]) -> None:
    assert analytics.total_invested(holdings) == 3500
    assert analytics.total_current_value(holdings) == 4000
    assert analytics.absolute_return_pct(3500, 4000) == pytest.approx(500 / 3500 * 100)
    assert analytics.absolute_return_pct(0, 100) is None
    assert analytics.absolute_return_pct(100, 80) == pytest.approx(-20.0)


def test_portfolio_aggregates(holdings: list[Holding]) -> None:
    p = Portfolio(source="csv", holdings=holdings)
    assert p.total_gain == 500
    assert p.absolute_return_pct == pytest.approx(500 / 3500 * 100)
    dumped = p.model_dump()
    assert dumped["total_current_value"] == 4000


def test_allocation_by_category(holdings: list[Holding]) -> None:
    slices = analytics.allocation_by_category(holdings)
    assert [s.label for s in slices] == ["Equity", "Debt", "Other"]  # zero-value Hybrid dropped
    by_label = {s.label: s for s in slices}
    assert by_label["Equity"].value == 2000
    assert by_label["Equity"].percent == pytest.approx(50.0)
    assert by_label["Other"].value == 1000
    assert sum(s.percent for s in slices) == pytest.approx(100.0)


def test_allocation_by_amc_and_plan(holdings: list[Holding]) -> None:
    amc = {s.label: s.value for s in analytics.allocation_by_amc(holdings)}
    assert amc == {"AMC1": 2000, "AMC2": 1000, "D": 1000}  # falls back to first word of name
    plan = analytics.allocation_by_plan(holdings)
    assert [(s.label, s.value) for s in plan] == [("Direct", 2000), ("Regular", 2000)]


def test_allocation_empty() -> None:
    assert analytics.allocation_by_category([]) == []


def test_sip_summary() -> None:
    hs = [
        holding(
            "A",
            "Equity",
            0,
            0,
            sip_running=True,
            sips=[Sip(amount=1000, frequency="Monthly"), Sip(amount=500, frequency="Weekly")],
        ),
        holding("B", "Equity", 0, 0, sip_running=True),
        holding("C", "Debt", 0, 0),
    ]
    summary = analytics.sip_summary(hs)
    assert summary.active_sip_count == 2
    assert summary.funds_with_sip == 2
    assert summary.monthly_sip_amount == pytest.approx(1000 + 500 * 52 / 12)


def test_fund_returns_merges_folios_and_uses_scheme_returns(holdings: list[Holding]) -> None:
    returns = {r.code: r for r in analytics.fund_returns(holdings)}
    a = returns["A"]
    assert a.invested_value == 1500
    assert a.current_value == 2000
    assert a.absolute_return_pct == pytest.approx(500 / 1500 * 100)
    assert a.returns == {"year_1": 12.0, "year_3": 15.5}  # non-numeric 'date' dropped
    assert returns["C"].absolute_return_pct == pytest.approx(-100.0)
    assert returns["D"].absolute_return_pct is None
    assert next(iter(returns)) == "A"  # sorted by current value desc


def test_compute_xirr_matches_pyxirr() -> None:
    flows = [
        CashFlow(date=date(2024, 1, 1), amount=-10000),
        CashFlow(date=date(2024, 7, 1), amount=-5000),
    ]
    result = analytics.compute_xirr(flows, 16500, date(2025, 1, 1))
    expected = xirr([date(2024, 1, 1), date(2024, 7, 1), date(2025, 1, 1)], [-10000, -5000, 16500])
    assert result == pytest.approx(expected * 100)


def test_compute_xirr_one_year_ten_percent() -> None:
    flows = [CashFlow(date=date(2023, 1, 1), amount=-1000)]
    assert analytics.compute_xirr(flows, 1100, date(2024, 1, 1)) == pytest.approx(10.0, abs=0.05)


def test_compute_xirr_insufficient_data() -> None:
    assert analytics.compute_xirr([], 1000, date(2024, 1, 1)) is None
    flows = [CashFlow(date=date(2023, 1, 1), amount=-1000)]
    assert analytics.compute_xirr(flows, 0, date(2024, 1, 1)) is None


def test_xirr_on_csv_fixture() -> None:
    portfolio = CSVPortfolioProvider(SAMPLE).get_portfolio()
    as_of = date(2026, 1, 1)
    expected = xirr(
        [cf.date for cf in portfolio.cashflows] + [as_of],
        [cf.amount for cf in portfolio.cashflows] + [portfolio.total_current_value],
    )
    assert analytics.compute_xirr(portfolio.cashflows, portfolio.total_current_value, as_of) == (
        pytest.approx(expected * 100)
    )
    # CSV portfolios report the computed XIRR; there is no Kuvera performance object.
    assert portfolio.performance is None
    assert portfolio.xirr == portfolio.computed_xirr


def test_dataframes(holdings: list[Holding]) -> None:
    p = Portfolio(source="csv", holdings=holdings)
    merged = analytics.holdings_dataframe(p)
    assert len(merged) == 4
    assert merged.loc[merged["Code"] == "A", "Folios"].item() == 2
    assert len(analytics.folios_dataframe(p)) == 5


def test_investment_by_year_from_cashflows() -> None:
    p = Portfolio(
        source="csv",
        holdings=[holding("A", "Equity", 4500, 5000)],
        cashflows=[
            CashFlow(date=date(2022, 3, 1), amount=-1000),
            CashFlow(date=date(2022, 9, 1), amount=-500),
            CashFlow(date=date(2024, 1, 1), amount=-3000),
            CashFlow(date=date(2024, 6, 1), amount=200),  # inflows are ignored
            CashFlow(date=date(2027, 1, 1), amount=-9999),  # future-dated: ignored
        ],
    )
    df = analytics.investment_by_year(p, as_of=date(2025, 5, 1))
    assert df["Year"].tolist() == [2022, 2023, 2024, 2025]
    assert df["Invested"].tolist() == [1500, 0, 3000, 0]
    assert df["Cumulative"].tolist() == [1500, 1500, 4500, 4500]
    assert df.attrs["approximate"] is False


def test_investment_by_year_sip_fallback() -> None:
    p = Portfolio(
        source="kuvera",
        holdings=[
            holding(
                "A",
                "Equity",
                0,
                0,
                sips=[
                    Sip(amount=1000, frequency="Monthly", start_date="2023-10-05"),
                    Sip(amount=3000, frequency="Quarterly", start_date="2024-01-01"),
                    Sip(amount=999, frequency="Monthly"),  # no start date -> ignored
                    Sip(amount=500, frequency="Monthly", start_date="2030-01-01"),  # future
                ],
            )
        ],
    )
    df = analytics.investment_by_year(p, as_of=date(2025, 3, 15))
    assert df.attrs["approximate"] is True
    assert df["Year"].tolist() == [2023, 2024, 2025]
    # 2023: Oct-Dec monthly; 2024: 12 monthly + 4 quarterly; 2025: Jan-Mar monthly + 1 quarterly.
    assert df["Invested"].tolist() == pytest.approx([3000, 12000 + 12000, 3000 + 3000])
    assert df["Cumulative"].iloc[-1] == pytest.approx(33000)


def test_investment_by_year_prefers_cashflows_over_sips() -> None:
    p = Portfolio(
        source="kuvera",
        holdings=[holding("A", "Equity", 0, 0, sips=[Sip(amount=1, start_date="2020-01-01")])],
        cashflows=[CashFlow(date=date(2024, 2, 1), amount=-100)],
    )
    df = analytics.investment_by_year(p, as_of=date(2024, 12, 31))
    assert df["Invested"].tolist() == [100]
    assert df.attrs["approximate"] is False


def test_investment_by_year_no_data() -> None:
    df = analytics.investment_by_year(
        Portfolio(source="csv", holdings=[holding("A", "Equity", 1, 1)])
    )
    assert df.empty
    assert list(df.columns) == ["Year", "Invested", "Cumulative"]


def test_project_growth_zero_return() -> None:
    df = analytics.project_growth(10000, 1000, 3, 0, 0)
    assert df["Year"].tolist() == [0, 1, 2, 3]
    assert df["Invested"].tolist() == pytest.approx([10000, 22000, 34000, 46000])
    assert df["Projected value"].tolist() == pytest.approx(df["Invested"].tolist())


def test_project_growth_step_up_math() -> None:
    df = analytics.project_growth(0, 1000, 3, 0, 10, current_invested=500)
    assert df["Monthly SIP"].tolist() == pytest.approx([0, 1000, 1100, 1210])
    assert df["Invested"].tolist() == pytest.approx([500, 12500, 25700, 40220])
    assert df["Projected value"].iloc[-1] == pytest.approx(12000 + 13200 + 14520)


def test_project_growth_compounds_lump_sum_annually() -> None:
    df = analytics.project_growth(100000, 0, 7, 12, 8)
    assert df["Projected value"].iloc[-1] == pytest.approx(100000 * 1.12**7)
    assert df["Invested"].iloc[-1] == pytest.approx(100000)


def test_project_growth_monthly_contributions_compound() -> None:
    df = analytics.project_growth(0, 1000, 1, 12, 0)
    r = 1.12 ** (1 / 12) - 1
    expected = sum(1000 * (1 + r) ** k for k in range(12))
    assert df["Projected value"].iloc[-1] == pytest.approx(expected)
