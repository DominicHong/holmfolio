"""Unit tests for THSDataSource._ttm_net_income (TTM 归母净利润).

Covers the trailing-12-month NI computation from the period-cumulative
``ni_attr_to_cs`` indicator, gated by each period's actual disclosure date:

- Quarterly reporters: TTM = C(latest) + C(prev fiscal-year end) - C(same).
- Companies with only annual/semi-annual reports whose latest published report
  is a fiscal-year end: TTM = C(latest).
- THS labels every annual report with 12/31 (including HK companies whose
  fiscal year ends in March or June), so a published annual can carry a label
  dated after the as-of date; such labels are still selected because the
  disclosure date, not the label, decides usability.
- Periods published after the as-of date are ignored.
- A+H dual-listed HK stocks fall back to the A-share disclosure date.
- Missing data falls back to C(latest) or 0.0.
"""

from datetime import date

import pytest

from backend.data_source import ths_source


def _facts(symbol: str, values: dict[str, tuple[float | None, str | None]]):
    """Build period facts for one symbol.

    ``values`` maps a report period (YYYYMMDD) to ``(ni, disclosure_date)``;
    ``disclosure_date`` is a YYYYMMDD string or ``None`` when unpublished.
    """
    return {
        period: {
            symbol: {"ni": ni, "equity": None, "disclosure_date": disclosure}
        }
        for period, (ni, disclosure) in values.items()
    }


def _ttm(symbol, as_of_date, facts, hk_stock_info=None):
    return ths_source._ttm_net_income(
        symbol, facts, hk_stock_info or {}, as_of_date
    )


def test_quarterly_reporter_latest_published_is_q1():
    # 0700.HK as of 2026-06-30: the H1 report (disclosed 2026-08-12) is not
    # public yet, so the latest published period is Q1 2026 (disclosed 5/13).
    # TTM = C(3/31/26) + C(12/31/25) - C(3/31/25)
    facts = _facts(
        "0700.HK",
        {
            "20260331": (58.093e9, "20260513"),
            "20251231": (224.842e9, "20260318"),
            "20250331": (47.821e9, "20250514"),
            "20260630": (114.115e9, "20260812"),
            "20250630": (103.449e9, "20250813"),
        },
    )
    assert _ttm("0700.HK", date(2026, 6, 30), facts) == pytest.approx(235.114e9)


def test_period_published_after_as_of_is_ignored():
    # Same data, but as of 2026-08-13 the H1 report is out and becomes the
    # latest published period.
    facts = _facts(
        "0700.HK",
        {
            "20260331": (58.093e9, "20260513"),
            "20251231": (224.842e9, "20260318"),
            "20250331": (47.821e9, "20250514"),
            "20260630": (114.115e9, "20260812"),
            "20250630": (103.449e9, "20250813"),
        },
    )
    assert _ttm("0700.HK", date(2026, 8, 13), facts) == pytest.approx(235.508e9)


def test_semi_annual_only_latest_is_annual():
    # 0837.HK as of 2026-08-19: the only published report is the FY2025
    # annual (12/31), which already covers 12 months.
    facts = _facts("0837.HK", {"20251231": (171.027e6, "20260330")})
    assert _ttm("0837.HK", date(2026, 8, 19), facts) == pytest.approx(171.027e6)


def test_shifted_annual_label_published_before_as_of():
    # THS stores 3818.HK's FY2026 annual (fiscal year ended 2026-03-31) under
    # the 20261231 label, published 2026-06-24. As of 2026-08-19 it is the
    # latest published report and already covers 12 months.
    facts = _facts(
        "3818.HK",
        {
            "20241231": (-639.359e6, "20240626"),
            "20250630": (136.965e6, "20241127"),
            "20251231": (207.0e6, "20250625"),
            "20260630": (203.773e6, "20251126"),
            "20261231": (-158.04e6, "20260624"),
        },
    )
    assert _ttm("3818.HK", date(2026, 8, 19), facts) == pytest.approx(-158.04e6)


def test_shifted_interim_is_latest_before_the_annual_is_out():
    # Same facts, but as of 2026-06-01 the FY2026 annual is not out yet, so
    # the latest published report is the 20260630-labelled interim.
    # TTM = C(6/30/26) + C(12/31/25) - C(6/30/25)
    facts = _facts(
        "3818.HK",
        {
            "20250630": (136.965e6, "20241127"),
            "20251231": (207.0e6, "20250625"),
            "20260630": (203.773e6, "20251126"),
            "20261231": (-158.04e6, "20260624"),
        },
    )
    assert _ttm("3818.HK", date(2026, 6, 1), facts) == pytest.approx(273.808e6)


def test_dual_listed_falls_back_to_a_share_disclosure_date():
    # 0941.HK has no HK disclosure date for Q3; the A-share filing date
    # (600941.SH, 2026-10-21) makes the period usable.
    facts = _facts(
        "0941.HK",
        {
            "20250630": (84.235e9, "20250807"),
            "20250930": (115.353e9, None),
            "20251231": (137.095e9, "20260326"),
            "20260630": (78.934e9, "20260813"),
            "20260930": (106.198e9, None),
        },
    )
    facts["20260930"]["600941.SH"] = {
        "ni": 106.198e9,
        "equity": None,
        "disclosure_date": "20261021",
    }
    hk_stock_info = {"0941.HK": {"a_share_symbol": "600941.SH"}}

    assert _ttm(
        "0941.HK", date(2026, 11, 30), facts, hk_stock_info
    ) == pytest.approx(127.94e9)
    # Before the A-share filing date the Q3 data must stay invisible.
    assert _ttm(
        "0941.HK", date(2026, 10, 20), facts, hk_stock_info
    ) == pytest.approx(78.934e9 + 137.095e9 - 84.235e9)


def test_earlier_of_the_two_disclosure_dates_wins():
    # The underlying report is public with the first announcement: 0981.HK
    # announced H1 on 2026-08-07, its A-share on 2026-08-28.
    facts = _facts(
        "0981.HK",
        {
            "20251231": (5.040734e9, "20260326"),
            "20260630": (4.5957255e9, "20260807"),
            "20250630": (2.300866e9, "20250829"),
        },
    )
    facts["20260630"]["688981.SH"] = {
        "ni": 4.467431e9,
        "equity": None,
        "disclosure_date": "20260828",
    }
    hk_stock_info = {"0981.HK": {"a_share_symbol": "688981.SH"}}

    assert _ttm(
        "0981.HK", date(2026, 8, 10), facts, hk_stock_info
    ) == pytest.approx(4.5957255e9 + 5.040734e9 - 2.300866e9)


def test_missing_disclosure_date_falls_back_to_statutory_deadline():
    # Data without any disclosure date: the statutory deadline (Aug 31 for an
    # A-share H1 report) decides, so the period stays invisible until then.
    facts = _facts(
        "600036.SH",
        {
            "20251231": (150.181e9, "20260328"),
            "20260331": (37.852e9, "20260429"),
            "20250331": (37.286e9, "20250430"),
            "20260630": (76.445e9, None),
            "20250630": (74.93e9, "20250830"),
        },
    )
    assert _ttm("600036.SH", date(2026, 8, 30), facts) == pytest.approx(
        37.852e9 + 150.181e9 - 37.286e9
    )
    assert _ttm("600036.SH", date(2026, 9, 1), facts) == pytest.approx(
        76.445e9 + 150.181e9 - 74.93e9
    )


def test_missing_same_period_falls_back_to_latest():
    # Latest published (6/30/26) but no value for the same period a year ago:
    # fall back to C(latest) when it is positive.
    facts = _facts("3818.HK", {"20260630": (100.0, "20251126")})
    assert _ttm("3818.HK", date(2026, 8, 19), facts) == pytest.approx(100.0)


def test_missing_same_period_with_negative_latest_returns_zero():
    facts = _facts("3818.HK", {"20260630": (-100.0, "20251126")})
    assert _ttm("3818.HK", date(2026, 8, 19), facts) == 0.0


def test_no_published_data_returns_zero():
    assert _ttm("9999.HK", date(2026, 8, 19), {}) == 0.0
