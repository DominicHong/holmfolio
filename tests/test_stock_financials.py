"""Test get_stock_financials with real data from THS API.

This test requires a valid THS (TongHuaShun iFinD) login.
Run with: python -m pytest tests/test_stock_financials.py -v -s

``as_of_date`` is point-in-time: only report periods whose actual disclosure
date is on or before it are used, so the expectations below are anchored on the
latest report that was public on each date (Q1 2026 for the June dates, Q3 2026
for the November date). Net income and equity always belong to the same report
period; total shares are read on the query date itself.
"""

import pytest
from datetime import date

from backend.data_source import THSDataSource


@pytest.mark.production
@pytest.mark.requires_sdk
class TestStockFinancialsRealData:
    """Test stock financials fetching with real THS API data."""

    @pytest.fixture(scope="class")
    def ths_data_source(self):
        """Create THSDataSource with real API connection."""
        return THSDataSource()

    def _assert_financials(self, results, as_of_date, expected, tolerance=10000):
        """Assert financials results match expected values."""
        symbols = list(expected.keys())

        print("\n" + "=" * 80)
        print(f"Stock Financials Test Results (as_of_date: {as_of_date}):")
        print("=" * 80)

        for symbol in symbols:
            assert symbol in results, f"Missing result for {symbol}"
            actual = results[symbol]
            exp = expected[symbol]

            print(f"\nSymbol: {symbol}")
            print(f"{'Indicator':<25} {'Expected':<20} {'Actual':<20} {'Diff':<15} {'Status'}")
            print("-" * 80)

            for key in ("total_shares", "equity_to_parent", "ni_to_parent"):
                expected_val = exp[key]
                actual_val = actual[key]
                diff = actual_val - expected_val
                status = "OK" if abs(diff) <= tolerance else "FAIL"
                print(
                    f"{key:<25} {expected_val:<20.2f} {actual_val:<20.2f} "
                    f"{diff:+.2f}        [{status}]"
                )

                assert abs(diff) <= tolerance, (
                    f"{symbol}.{key}: expected {expected_val}, got {actual_val}, "
                    f"diff = {diff}"
                )

        print("\n" + "=" * 80)

    def test_get_stock_financials_20260630(self, ths_data_source):
        """Test get_stock_financials for 2026-06-30.

        On that date the 2026 H1 reports were not public yet (Tencent disclosed
        on 2026-08-12, CMB on 2026-08-29), so both stocks use 2026Q1:

        - 00700.HK:
            total_shares = 9092234841
            equity_belong_to_parent = 1127652000000.00 (2026Q1)
            ni_to_parent = 235114000000.00 (TTM through 2026Q1)
        - 600036.SH:
            total_shares = 25219845601
            equity_belong_to_parent = 1282355000000.00 (2026Q1)
            ni_to_parent = 150747000000.00 (TTM through 2026Q1)

        Tolerance: 1,000,000
        """
        symbols = ["00700.HK", "600036.SH"]
        as_of_date = date(2026, 6, 30)

        expected = {
            "00700.HK": {
                "total_shares": 9092234841,
                "equity_to_parent": 1127652000000.00,
                "ni_to_parent": 235114000000.00,
            },
            "600036.SH": {
                "total_shares": 25219845601,
                "equity_to_parent": 1282355000000.00,
                "ni_to_parent": 150747000000.00,
            },
        }

        results = ths_data_source.get_stock_financials(
            symbols=symbols,
            as_of_date=as_of_date,
        )

        self._assert_financials(results, as_of_date, expected, tolerance=1000000)

    def test_get_stock_financials_20260522(self, ths_data_source):
        """Test get_stock_financials for 2026-05-22 (within Q2 2026).

        2026Q1 was already public (Tencent disclosed on 2026-05-13, CMB on
        2026-04-29), so equity and TTM ni are the same as for 2026-06-30 while
        the share count is the one on the earlier date. Tolerance: 10,000.
        """
        symbols = ["00700.HK", "600036.SH"]
        as_of_date = date(2026, 5, 22)

        expected = {
            "00700.HK": {
                "total_shares": 9118020607,
                "equity_to_parent": 1127652000000.00,
                "ni_to_parent": 235114000000.00,
            },
            "600036.SH": {
                "total_shares": 25219845601,
                "equity_to_parent": 1282355000000.00,
                "ni_to_parent": 150747000000.00,
            },
        }

        results = ths_data_source.get_stock_financials(
            symbols=symbols,
            as_of_date=as_of_date,
        )

        self._assert_financials(results, as_of_date, expected, tolerance=10_000)

    def test_get_stock_financials_20261130(self, ths_data_source):
        """Test get_stock_financials for 2026-11-30 (after the Q3 reports).

        2026Q3 was public by then (Tencent disclosed on 2026-11-18, CMB on
        2026-10-31), so both stocks use it:

        - 00700.HK:
            total_shares = 9090558139
            equity_belong_to_parent = 1211581000000.00 (2026Q3)
            ni_to_parent = 235987000000.00 (TTM through 2026Q3)
        - 600036.SH:
            total_shares = 25219845601
            equity_belong_to_parent = 1381986000000.00 (2026Q3)
            ni_to_parent = 152885000000.00 (TTM through 2026Q3)

        Tolerance: 1,000,000
        """
        symbols = ["00700.HK", "600036.SH"]
        as_of_date = date(2026, 11, 30)

        expected = {
            "00700.HK": {
                "total_shares": 9090558139,
                "equity_to_parent": 1211581000000.00,
                "ni_to_parent": 235987000000.00,
            },
            "600036.SH": {
                "total_shares": 25219845601,
                "equity_to_parent": 1381986000000.00,
                "ni_to_parent": 152885000000.00,
            },
        }

        results = ths_data_source.get_stock_financials(
            symbols=symbols,
            as_of_date=as_of_date,
        )

        self._assert_financials(results, as_of_date, expected, tolerance=1000000)


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
