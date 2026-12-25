"""Unit tests for THSDataSource report-period selection.

Covers ``_report_period_window``, ``_quarter_labels_ending_at``,
``_disclosure_deadline``, ``_period_known_date``, ``_latest_published_period``
and ``_resolve_report_dates_for_symbol``:

- The scanned window reaches one year past the as-of date, because THS labels
  every annual report with 12/31 of the calendar year in which the fiscal year
  ends (a HK report published before the as-of date can carry a later label).
- A period is usable only once its actual disclosure date has passed; the
  earlier of the HK and A-share filing dates wins for A+H dual-listed stocks.
- Data without any disclosure date falls back to the statutory deadline, which
  can only delay adoption, never leak a report published later.
- The dividend window is the 4 quarter-end labels ending at the latest
  published period.
"""

from datetime import date

from backend.data_source import ths_source

HK_INFO_AH = {
    "0177.HK": {
        "symbol": "0177.HK",
        "is_red_chip": False,
        "is_dual_listed": True,
        "a_share_symbol": "600377.SH",
    }
}


def _facts(symbol: str, values: dict[str, tuple[float | None, str | None]]):
    """Build period facts for one symbol from ``{period: (ni, disclosure_date)}``."""
    return {
        period: {
            symbol: {"ni": ni, "equity": None, "disclosure_date": disclosure}
        }
        for period, (ni, disclosure) in values.items()
    }


# ---------------------------------------------------------------------------
# _disclosure_deadline rule checks
# ---------------------------------------------------------------------------


def test_deadline_a_share_rules():
    assert ths_source._disclosure_deadline("600036.SH", "20260331", {}) == date(2026, 4, 30)
    assert ths_source._disclosure_deadline("600036.SH", "20260630", {}) == date(2026, 8, 31)
    assert ths_source._disclosure_deadline("600036.SH", "20250930", {}) == date(2025, 10, 31)
    assert ths_source._disclosure_deadline("600036.SH", "20251231", {}) == date(2026, 4, 30)


def test_deadline_hk_stock_uses_hk_rules():
    assert ths_source._disclosure_deadline("0700.HK", "20260331", {}) == date(2026, 4, 30)
    assert ths_source._disclosure_deadline("0700.HK", "20260630", {}) == date(2026, 8, 31)
    assert ths_source._disclosure_deadline("0700.HK", "20250930", {}) == date(2025, 10, 31)
    # HK annual report is due Mar 31 (vs Apr 30 for A-shares)
    assert ths_source._disclosure_deadline("0700.HK", "20251231", {}) == date(2026, 3, 31)


def test_deadline_dual_listed_a_share_uses_hk_rules():
    # 600377.SH is the A-share of 0177.HK (from the cache reverse lookup)
    assert ths_source._disclosure_deadline(
        "600377.SH", "20251231", HK_INFO_AH
    ) == date(2026, 3, 31)
    # Same A-share without the A+H cache entry falls back to A-share rules
    assert ths_source._disclosure_deadline(
        "600377.SH", "20251231", {}
    ) == date(2026, 4, 30)


# ---------------------------------------------------------------------------
# Period window helpers
# ---------------------------------------------------------------------------


def test_report_period_window_reaches_a_year_forward():
    labels = ths_source._report_period_window(date(2026, 6, 30))

    assert labels[0] == "20271231"
    assert labels[-1] == "20240331"
    assert len(labels) == 16
    assert labels == sorted(labels, reverse=True)


def test_quarter_labels_ending_at_rolls_over_years():
    assert ths_source._quarter_labels_ending_at("20260331", 4) == [
        "20260331",
        "20251231",
        "20250930",
        "20250630",
    ]
    assert ths_source._quarter_labels_ending_at("20251231", 2) == [
        "20251231",
        "20250930",
    ]


# ---------------------------------------------------------------------------
# _period_known_date
# ---------------------------------------------------------------------------


def test_known_date_uses_own_disclosure_date():
    facts = _facts("600036.SH", {"20260630": (76.445e9, "20260829")})
    assert ths_source._period_known_date(
        "600036.SH", "20260630", facts, {}
    ) == date(2026, 8, 29)


def test_known_date_takes_the_earlier_of_dual_listed_filings():
    facts = _facts("0981.HK", {"20260630": (4.5957e9, "20260807")})
    facts["20260630"]["688981.SH"] = {
        "ni": 4.4674e9,
        "equity": None,
        "disclosure_date": "20260828",
    }
    hk_stock_info = {"0981.HK": {"a_share_symbol": "688981.SH"}}

    assert ths_source._period_known_date(
        "0981.HK", "20260630", facts, hk_stock_info
    ) == date(2026, 8, 7)


def test_known_date_falls_back_to_a_share_when_hk_has_none():
    facts = _facts("0941.HK", {"20260930": (106.198e9, None)})
    facts["20260930"]["600941.SH"] = {
        "ni": 106.198e9,
        "equity": None,
        "disclosure_date": "20261021",
    }
    hk_stock_info = {"0941.HK": {"a_share_symbol": "600941.SH"}}

    assert ths_source._period_known_date(
        "0941.HK", "20260930", facts, hk_stock_info
    ) == date(2026, 10, 21)


def test_known_date_falls_back_to_statutory_deadline_without_any_date():
    facts = _facts("600036.SH", {"20260630": (76.445e9, None)})
    assert ths_source._period_known_date(
        "600036.SH", "20260630", facts, {}
    ) == date(2026, 8, 31)


def test_known_date_is_none_without_data():
    facts = _facts("600036.SH", {"20260630": (None, None)})
    assert ths_source._period_known_date("600036.SH", "20260630", facts, {}) is None
    assert ths_source._period_known_date("600036.SH", "20260331", facts, {}) is None


# ---------------------------------------------------------------------------
# _latest_published_period / _resolve_report_dates_for_symbol
# ---------------------------------------------------------------------------


def test_latest_published_period_ignores_periods_disclosed_later():
    facts = _facts(
        "0700.HK",
        {
            "20260331": (58.093e9, "20260513"),
            "20260630": (114.115e9, "20260812"),
        },
    )
    assert ths_source._latest_published_period(
        "0700.HK", facts, {}, date(2026, 6, 30)
    ) == "20260331"
    assert ths_source._latest_published_period(
        "0700.HK", facts, {}, date(2026, 8, 12)
    ) == "20260630"


def test_latest_published_period_skips_entries_without_data():
    facts = _facts(
        "0700.HK",
        {
            "20260331": (58.093e9, "20260513"),
            "20260630": (None, "20260812"),
        },
    )
    assert ths_source._latest_published_period(
        "0700.HK", facts, {}, date(2026, 8, 20)
    ) == "20260331"


def test_latest_published_period_follows_disclosure_date_not_label():
    # 3818.HK's annual is stored under the 20261231 label but published in
    # June 2026, earlier than the 20260630-labelled interim of November 2025
    # is... not the case here: the point is that the label order and the
    # publication order can differ, and publication order decides.
    facts = _facts(
        "3818.HK",
        {
            "20251231": (207.0e6, "20250625"),
            "20260630": (203.773e6, "20251126"),
            "20261231": (-158.04e6, "20260624"),
        },
    )
    assert ths_source._latest_published_period(
        "3818.HK", facts, {}, date(2026, 6, 1)
    ) == "20260630"
    assert ths_source._latest_published_period(
        "3818.HK", facts, {}, date(2026, 8, 19)
    ) == "20261231"


def test_report_dates_anchor_on_latest_published_period():
    facts = _facts(
        "600036.SH",
        {
            "20250930": (113.772e9, "20251030"),
            "20251231": (150.181e9, "20260328"),
            "20260331": (37.852e9, "20260429"),
            "20260630": (76.445e9, "20260829"),
        },
    )
    # Before the H1 report is out the window ends at Q1.
    assert ths_source._resolve_report_dates_for_symbol(
        "600036.SH", facts, {}, date(2026, 8, 4)
    ) == ["20260331", "20251231", "20250930", "20250630"]
    # Once H1 is out the window moves forward.
    assert ths_source._resolve_report_dates_for_symbol(
        "600036.SH", facts, {}, date(2026, 8, 29)
    ) == ["20260630", "20260331", "20251231", "20250930"]


def test_report_dates_use_shifted_hk_annual_label():
    facts = _facts(
        "3818.HK",
        {
            "20251231": (207.0e6, "20250625"),
            "20260630": (203.773e6, "20251126"),
            "20261231": (-158.04e6, "20260624"),
        },
    )
    assert ths_source._resolve_report_dates_for_symbol(
        "3818.HK", facts, {}, date(2026, 8, 19)
    ) == ["20261231", "20260930", "20260630", "20260331"]


def test_report_dates_empty_when_nothing_is_published():
    facts = _facts("600036.SH", {"20260630": (76.445e9, "20260829")})
    assert ths_source._resolve_report_dates_for_symbol(
        "600036.SH", facts, {}, date(2026, 6, 30)
    ) == []
