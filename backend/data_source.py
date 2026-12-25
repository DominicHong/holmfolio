import json
import re
import urllib.request

import akshare as ak
import pandas as pd
from decimal import Decimal
from dotenv import dotenv_values
from backend import logger
from backend.ai.ai_client import ai_agent_client
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

try:
    from iFinDPy import THS_iFinDLogin, THS_HD, THS_HQ, THS_BD

    IFIND_SDK_AVAILABLE = True
except ImportError:
    # iFinDPy ships Windows/Linux builds only: on platforms without it
    # (e.g. macOS) every THS-based feature falls back to the iFinD HTTP API.
    IFIND_SDK_AVAILABLE = False
    THS_iFinDLogin = THS_HD = THS_HQ = THS_BD = None
    logger.warning(
        "iFinDPy SDK is not available; using the iFinD HTTP API fallback "
        "(set IFIND_DATASOURCE_KEY in .env)"
    )

ROOT_PATH = Path(__file__).parent.parent
HK_STOCK_CACHE_FILE = ROOT_PATH / "data" / "hk_stock_cache.json"

_ENV = dotenv_values(ROOT_PATH / ".env")

IFIND_HTTP_BASE = "https://quantapi.51ifind.com/api/v1"
DAILY_BAR_FIELDS = ["open", "high", "low", "close", "volume", "amt"]


class AKShareDataSource:
    """
    Wrapper class for AKShare data fetching with automatic fallback mechanism.
    When one API fails, it automatically tries alternative APIs.
    """

    CURRENCY_SYMBOL_MAP = {
        "USD": "美元",
        "HKD": "港币",
        "EUR": "欧元",
        "GBP": "英镑",
        "JPY": "日元",
        "CAD": "加拿大元",
        "AUD": "澳大利亚元",
        "NZD": "新西兰元",
        "CHF": "瑞士法郎",
        "SGD": "新加坡元",
        "KRW": "韩国元",
        "MOP": "澳门元",
        "THB": "泰国铢",
        "PHP": "菲律宾比索",
        "SEK": "瑞典克朗",
        "DKK": "丹麦克朗",
        "NOK": "挪威克朗",
    }

    def __init__(self):
        self.fallback_map = {
            "stock_zh_a_hist": ["stock_zh_a_daily", "stock_zh_a_hist_tx"],
            "stock_hk_hist": ["stock_hk_daily"],
            "fund_etf_hist_em": ["fund_etf_hist_sina"],
            "bond_zh_hs_daily": [],
        }

        self._fund_dividends_by_year: dict[int, pd.DataFrame] = {}

        self.fallback_configs = {
            "stock_zh_a_daily": {
                "param_map": {},
                "param_filter": ["period"],
            },
            "stock_zh_a_hist_tx": {
                "param_map": {},
                "param_filter": ["period"],
            },
            "stock_hk_daily": {
                "param_map": {},
                "param_filter": ["period", "start_date", "end_date", "adjust"],
            },
            "fund_etf_hist_sina": {
                "param_map": {},
                "param_filter": ["period", "start_date", "end_date", "adjust"],
            },
        }

    def _convert_symbol(self, api_name: str, symbol: str) -> str:
        """
        Convert standard symbol to API-specific format.

        Different AKShare APIs require different symbol formats:
        - A Stock APIs (stock_zh_a_hist, stock_zh_a_daily, stock_zh_a_hist_tx):
        - HK Stock APIs (stock_hk_hist, stock_hk_daily):
        - ETF API (fund_etf_hist_em, fund_etf_hist_sina):

        Args:
            api_name: Name of the AKShare API function
            symbol: Standard symbol with suffix (e.g., "000001.SZ", "00700.HK")

        Returns:
            API-specific symbol format
        """
        # East Money API symbol format
        # No market indicator: e.g., "510050.SH" -> "510050", "159915.SZ" -> "159915"
        # Sina HK API symbol format: e.g., "00700.HK" -> "00700"
        if api_name in (
            "stock_zh_a_hist",
            "stock_hk_hist",
            "stock_hk_daily",
            "fund_etf_hist_em",
        ):
            return (
                symbol.replace(".SH", "")
                .replace(".SZ", "")
                .replace(".BJ", "")
                .replace(".HK", "")
            )

        # Sina and Tencent API A Share symbol format
        # Add lowercase prefix, e.g., "510050.SH" -> "sh510050", "159915.SZ" -> "sz159915"
        if api_name in (
            "stock_zh_a_daily",
            "stock_zh_a_hist_tx",
            "fund_etf_hist_sina",
            "bond_zh_hs_daily",
        ):
            if ".SH" in symbol:
                return "sh" + symbol.replace(".SH", "")
            elif ".SZ" in symbol:
                return "sz" + symbol.replace(".SZ", "")
            elif ".BJ" in symbol:
                return "bj" + symbol.replace(".BJ", "")
            return symbol

        # Unknown API: return symbol as-is
        return symbol

    def _normalize_df(
        self, df: pd.DataFrame, start_date: date, end_date: date
    ) -> pd.DataFrame:
        """
        Normalize DataFrame columns and filter by date range.

        Args:
            df: Raw DataFrame from AKShare
            start_date: Start date for filtering
            end_date: End date for filtering

        Returns:
            Normalized DataFrame with 'date' and 'close' columns
        """
        df = df.rename(columns={"日期": "date", "收盘": "close"})
        df["date"] = pd.to_datetime(df["date"]).dt.date
        df = df[(df["date"] >= start_date) & (df["date"] <= end_date)]
        return df[["date", "close"]]

    def _try_fetch(self, fetch_func, *args, **kwargs) -> tuple[pd.DataFrame, str]:
        """
        Try to fetch data with a single function.

        Args:
            fetch_func: The AKShare function to call
            *args, **kwargs: Arguments to pass to the function

        Returns:
            Tuple of (DataFrame with data or empty DataFrame if failed, source name)
        """
        try:
            df = fetch_func(*args, **kwargs)
            if df is not None and not df.empty:
                return df, fetch_func.__name__
        except Exception as e:
            logger.debug(f"Fetch failed with {fetch_func.__name__}: {e}")
        return pd.DataFrame(), ""

    def _prepare_fallback_params(self, fallback_name: str, **kwargs) -> dict:
        """
        Prepare parameters for fallback function based on its configuration.

        Args:
            fallback_name: Name of the fallback function
            **kwargs: Original parameters

        Returns:
            Transformed parameters dict for the fallback function
        """
        config = self.fallback_configs.get(fallback_name, {})
        param_map = config.get("param_map", {})
        param_filter = config.get("param_filter", [])

        # Start with original params
        fallback_params = dict(kwargs)

        # Apply parameter name mapping
        for old_key, new_key in param_map.items():
            if old_key in fallback_params:
                value = fallback_params.pop(old_key)
                fallback_params[new_key] = value

        # Apply symbol conversion for the specific API
        if "symbol" in fallback_params:
            original_symbol = fallback_params["symbol"]
            fallback_params["symbol"] = self._convert_symbol(
                fallback_name, original_symbol
            )

        # Filter out unsupported parameters
        for param in param_filter:
            fallback_params.pop(param, None)

        return fallback_params

    def _fetch_with_fallback(
        self, primary_func_name: str, *args, **kwargs
    ) -> tuple[pd.DataFrame, str]:
        """
        Fetch data with automatic fallback to alternative functions.

        Args:
            primary_func_name: Name of the primary AKShare function
            *args, **kwargs: Arguments to pass to the functions

        Returns:
            Tuple of (DataFrame with data or empty DataFrame if all failed, source name)
        """
        # Convert symbol for primary function
        primary_params = dict(kwargs)
        if "symbol" in primary_params:
            original_symbol = primary_params["symbol"]
            primary_params["symbol"] = self._convert_symbol(
                primary_func_name, original_symbol
            )

        # Try primary function
        primary_func = getattr(ak, primary_func_name)
        df, source = self._try_fetch(primary_func, *args, **primary_params)
        if not df.empty:
            return df, source

        # Try fallback functions
        fallback_funcs = self.fallback_map.get(primary_func_name, [])
        for fallback_name in fallback_funcs:
            logger.info(f"Trying fallback function: {fallback_name}")
            try:
                fallback_func = getattr(ak, fallback_name)
                fallback_params = self._prepare_fallback_params(fallback_name, **kwargs)
                df, source = self._try_fetch(fallback_func, **fallback_params)
                if not df.empty:
                    logger.info(
                        f"Successfully fetched data using fallback: {fallback_name}"
                    )
                    return df, source
            except Exception as e:
                logger.debug(f"Fallback {fallback_name} also failed: {e}")
                continue

        logger.warning(f"All fetch attempts failed for {primary_func_name}")
        return pd.DataFrame(), ""

    def fetch_historical_prices(
        self,
        symbol: str,
        asset_type: str,
        start_date: date,
        end_date: date,
        adjust: str = "",
    ) -> tuple[pd.DataFrame, str]:
        """
        Fetch historical daily close prices from AKShare API with fallback support.

        Args:
            symbol: Asset symbol (e.g., "000001.SZ", "00700.HK")
            asset_type: Asset type ("stock" or "etf" or "bond")
            start_date: Start date as datetime.date object
            end_date: End date as datetime.date object
            adjust: Adjustment type ("" for non-adjusted, "qfq" for forward-adjustment, "hfq" for backward-adjustment)

        Returns:
            Tuple of (DataFrame with historical price data containing 'date' and 'close' columns, source name)
        """
        start_str = start_date.strftime("%Y%m%d")
        end_str = end_date.strftime("%Y%m%d")

        match (asset_type, symbol):
            # Chinese A-Shares (.SH or .SZ)
            case ("stock", s) if s.endswith(".SH") or s.endswith(".SZ"):
                df, source = self._fetch_with_fallback(
                    "stock_zh_a_hist",
                    symbol=symbol,
                    period="daily",
                    start_date=start_str,
                    end_date=end_str,
                    adjust=adjust,
                )
                if not df.empty:
                    return self._normalize_df(df, start_date, end_date), source
            # Hong Kong Stocks (.HK)
            case ("stock", s) if s.endswith(".HK"):
                df, source = self._fetch_with_fallback(
                    "stock_hk_hist",
                    symbol=symbol,
                    period="daily",
                    start_date=start_str,
                    end_date=end_str,
                    adjust=adjust,
                )
                if not df.empty:
                    return self._normalize_df(df, start_date, end_date), source
            # Chinese ETFs (.SH or .SZ)
            case ("etf", s) if s.endswith(".SH") or s.endswith(".SZ"):
                df, source = self._fetch_with_fallback(
                    "fund_etf_hist_em",
                    symbol=symbol,
                    period="daily",
                    start_date=start_str,
                    end_date=end_str,
                    adjust=adjust,
                )
                if not df.empty:
                    return self._normalize_df(df, start_date, end_date), source
            # HK ETFs (.HK)
            case ("etf", s) if s.endswith(".HK"):
                df, source = self._fetch_with_fallback(
                    "stock_hk_hist",
                    symbol=symbol,
                    period="daily",
                    start_date=start_str,
                    end_date=end_str,
                    adjust=adjust,
                )
                if not df.empty:
                    return self._normalize_df(df, start_date, end_date), source
            # Chinese Bonds (.SH or .SZ)
            case ("bond", s) if s.endswith(".SH") or s.endswith(".SZ"):
                df, source = self._fetch_with_fallback(
                    "bond_zh_hs_daily",
                    symbol=symbol,
                )
                if not df.empty:
                    return self._normalize_df(df, start_date, end_date), source
            # HK Bonds (.HK)
            case ("bond", s) if s.endswith(".HK"):
                df, source = self._fetch_with_fallback(
                    "stock_hk_hist",
                    symbol=symbol,
                    period="daily",
                    start_date=start_str,
                    end_date=end_str,
                    adjust=adjust,
                )
                if not df.empty:
                    return self._normalize_df(df, start_date, end_date), source

        logger.warning(f"No data found for symbol: {symbol}, type: {asset_type}")
        return pd.DataFrame(), ""

    def fetch_exchange_rates(
        self,
        currency_code: str,
        start_date: date,
        end_date: date,
    ) -> tuple[pd.DataFrame, str]:
        """
        Fetch historical exchange rates (XXX/CNY) from Bank of China via Sina Finance.

        Args:
            currency_code: Currency code (e.g., "USD", "HKD", "EUR")
            start_date: Start date as datetime.date object
            end_date: End date as datetime.date object

        Returns:
            Tuple of (DataFrame with exchange rate data, source name)
            DataFrame columns: 'date', 'buy_rate' (中行汇买价)
        """
        if currency_code not in self.CURRENCY_SYMBOL_MAP:
            logger.warning(f"Unsupported currency code: {currency_code}")
            return pd.DataFrame(), ""

        symbol = self.CURRENCY_SYMBOL_MAP[currency_code]
        start_str = start_date.strftime("%Y%m%d")
        end_str = end_date.strftime("%Y%m%d")

        try:
            df = ak.currency_boc_sina(
                symbol=symbol,
                start_date=start_str,
                end_date=end_str,
            )
            if df is not None and not df.empty:
                df = df.rename(columns={"日期": "date", "中行汇买价": "buy_rate"})
                df["date"] = pd.to_datetime(df["date"]).dt.date
                df = df[["date", "buy_rate"]]
                df["buy_rate"] = df["buy_rate"]/100
                return df, "currency_boc_sina"
        except Exception as e:
            logger.warning(f"Failed to fetch exchange rates for {currency_code}: {e}")

        return pd.DataFrame(), ""

    @staticmethod
    def _parse_a_share_scheme_per_share(scheme_text: str) -> Decimal | None:
        """Parse the cash dividend per share (before tax) from an A-share scheme text.

        A-share schemes are written per 10 shares, e.g. "10派17.38元(含税)" or
        "10派8元转12股派39.74元(含税)". The cash part is the amount following
        "派" and is divided by 10 to get the per-share value.

        Args:
            scheme_text: Raw scheme text from THS dividend data.

        Returns:
            Cash dividend per share before tax, or None when the text carries
            no cash dividend (e.g. "不分配不转增").
        """
        match = re.search(r"派([\d.]+)元", scheme_text)
        if not match:
            return None
        return Decimal(match.group(1)) / 10

    @staticmethod
    def _parse_hk_payout_per_share(plan_text: str) -> Decimal | None:
        """Parse the cash dividend per share (before tax, in HKD) from an HK payout plan.

        HK payout plans are written per share, e.g. "每股5.3港元" or
        "每股派港币0.3元(相当于港币0.328元)". The HKD amount is preferred
        (the HKD-equivalent is given in parentheses when the dividend is
        declared in another currency); otherwise the plain per-share amount
        is used.

        Args:
            plan_text: Raw payout plan text from THS HK dividend data.

        Returns:
            Cash dividend per share in HKD, or None when no cash amount can
            be parsed (e.g. share-based special distributions).
        """
        for pattern in (r"每股([\d.]+)港元", r"港币([\d.]+)元", r"每股派(?:人民币)?([\d.]+)元"):
            match = re.search(pattern, plan_text)
            if match:
                return Decimal(match.group(1))
        return None

    def _get_a_share_dividend_history(self, symbol: str) -> list[dict]:
        """Get implemented cash-dividend events for an A-share from THS data.

        Uses ``ak.stock_fhps_detail_ths``, which reports per 10-share schemes
        with the record date (A股股权登记日) and the ex-dividend date
        (A股除权除息日). Only rows with progress "实施方案" (implemented)
        and a positive cash dividend are kept; proposals and
        "不分配不转增" rows are dropped.

        Args:
            symbol: A-share symbol, e.g. "600036.SH".

        Returns:
            List of dicts with keys ``report_date``, ``record_date``,
            ``received_date``, ``per_share`` (before tax, CNY) and ``scheme``.
        """
        code = (
            symbol.replace(".SH", "")
            .replace(".SZ", "")
            .replace(".BJ", "")
        )
        try:
            df = ak.stock_fhps_detail_ths(symbol=code)
        except Exception as e:
            logger.warning(f"Failed to fetch THS dividend history for {symbol}: {e}")
            return []

        record_date_col = "A股股权登记日" if "A股股权登记日" in df.columns else "B股股权登记日"
        received_date_col = "A股除权除息日" if "A股除权除息日" in df.columns else "B股除权除息日"

        events: list[dict] = []
        if df is None or df.empty:
            return events

        for _, row in df.iterrows():
            progress = str(row.get("方案进度") or "")
            if progress != "实施方案":
                continue
            scheme = str(row.get("分红方案说明") or "")
            per_share = self._parse_a_share_scheme_per_share(scheme)
            if per_share is None or per_share <= 0:
                continue
            record_date_raw = row.get(record_date_col)
            received_date_raw = row.get(received_date_col)
            record_date = None
            received_date = None
            if pd.notna(record_date_raw):
                record_date = pd.to_datetime(record_date_raw).date()
            if pd.notna(received_date_raw):
                received_date = pd.to_datetime(received_date_raw).date()
            if record_date is None or received_date is None:
                continue
            events.append(
                {
                    "report_date": str(row.get("报告期") or ""),
                    "record_date": record_date,
                    "received_date": received_date,
                    "per_share": per_share,
                    "scheme": scheme,
                }
            )
        return events

    def _get_hk_dividend_history(self, symbol: str) -> list[dict]:
        """Get cash-dividend events for an HK stock from East Money data.

        Uses ``ak.stock_hk_dividend_payout_em`` (5-digit symbol code), where
        the record date is 除净日 - 1 and the received date is 发放日
        (equivalent to THS's 派息日). Special distributions are excluded.

        Args:
            symbol: HK symbol, e.g. "00700.HK".

        Returns:
            List of dicts with keys ``report_date``, ``record_date``,
            ``received_date``, ``per_share`` (before tax, HKD) and ``scheme``.
        """
        code = symbol.replace(".HK", "")
        try:
            df = ak.stock_hk_dividend_payout_em(symbol=code)
        except Exception as e:
            logger.warning(f"Failed to fetch EM HK dividend history for {symbol}: {e}")
            return []

        events: list[dict] = []
        if df is None or df.empty:
            return events

        for _, row in df.iterrows():
            dist_type = str(row.get("分配类型") or "")
            if dist_type == "特别分配":
                continue
            scheme = str(row.get("分红方案") or "")
            per_share = self._parse_hk_payout_per_share(scheme)
            if per_share is None or per_share <= 0:
                continue
            ex_date_raw = row.get("除净日")
            received_date_raw = row.get("发放日")
            ex_date = None
            received_date = None
            if pd.notna(ex_date_raw):
                ex_date = pd.to_datetime(ex_date_raw).date()
            if pd.notna(received_date_raw):
                received_date = pd.to_datetime(received_date_raw).date()
            if ex_date is None or received_date is None:
                continue
            events.append(
                {
                    "report_date": str(row.get("财政年度") or ""),
                    "record_date": ex_date - timedelta(days=1),
                    "received_date": received_date,
                    "per_share": per_share,
                    "scheme": scheme,
                }
            )
        return events

    def _get_fund_dividend_history(
        self, symbol: str, start_year: int = 2000
    ) -> list[dict]:
        """Get cash-dividend events for an A-share-listed fund/ETF.

        Uses ``ak.fund_fh_em`` (天天基金-基金分红), which lists per-year
        dividend records for all fund types (ETF, LOF, open-end, bond funds,
        REITs, QDII). The record date is 权益登记日 and the received date is
        分红发放日. Year snapshots are cached per instance so that multiple
        funds share the same fetches.

        Args:
            symbol: Fund/ETF symbol, e.g. "510900.SH" or "159915.SZ".
            start_year: First year to scan (inclusive).

        Returns:
            List of dicts with keys ``report_date`` (str), ``record_date``,
            ``received_date``, ``per_share`` (CNY per share) and ``scheme``.
        """
        code = (
            symbol.replace(".SH", "")
            .replace(".SZ", "")
            .replace(".BJ", "")
        )
        events: list[dict] = []
        current_year = date.today().year
        for year in range(start_year, current_year + 1):
            df = self._fund_dividends_by_year.get(year)
            if df is None:
                try:
                    df = ak.fund_fh_em(year=str(year))
                except Exception as e:
                    logger.warning(f"Failed to fetch fund dividend history for {symbol} ({year}): {e}")
                    continue
                self._fund_dividends_by_year[year] = df
            if df is None or df.empty:
                continue

            for _, row in df.iterrows():
                if str(row.get("基金代码") or "") != code:
                    continue
                scheme = str(row.get("基金简称") or "")
                per_share = row.get("分红")
                if pd.isna(per_share) or per_share <= 0:
                    continue
                record_date_raw = row.get("权益登记日")
                received_date_raw = row.get("分红发放日")
                record_date = None
                received_date = None
                if pd.notna(record_date_raw):
                    record_date = pd.to_datetime(record_date_raw).date()
                if pd.notna(received_date_raw):
                    received_date = pd.to_datetime(received_date_raw).date()
                if record_date is None or received_date is None:
                    continue
                events.append(
                    {
                        "report_date": str(row.get("除息日期") or "")[:10],
                        "record_date": record_date,
                        "received_date": received_date,
                        "per_share": Decimal(str(per_share)),
                        "scheme": f"{scheme} 分红",
                    }
                )

        events.sort(key=lambda e: e["record_date"])
        return events

    def get_dividend_history(
        self,
        symbol: str,
        asset_type: str | None = None,
        start_year: int | None = None,
    ) -> list[dict]:
        """Get historical cash-dividend events for a symbol via AKShare.

        A-shares use THS dividend data (``stock_fhps_detail_ths``) and HK
        stocks use East Money data (``stock_hk_dividend_payout_em``).
        A-share-listed funds and ETFs use 天天基金 data (``fund_fh_em``).
        Only implemented distributions with a positive cash dividend are
        returned. Each event carries both the record date (shares held on
        that date receive the dividend) and the received date (除权除息日 for
        A-shares, 发放日 for HK stocks, 分红发放日 for funds).

        Bonds and HK-listed funds/ETFs have no AKShare dividend source and
        are skipped without any network call.

        Args:
            symbol: Asset symbol, e.g. "600036.SH" or "00700.HK".
            asset_type: Asset type (stock, bond, fund, etf, cash). When
                given and unsupported (bond, cash, or HK fund/ETF), no fetch
                is attempted.
            start_year: First year to scan for fund dividends (inclusive).

        Returns:
            List of dicts with keys ``report_date`` (str), ``record_date``
            (date), ``received_date`` (date), ``per_share`` (Decimal, before
            tax, in the asset's trading currency) and ``scheme`` (str).
        """
        if symbol.endswith((".SH", ".SZ", ".BJ")):
            if asset_type in ("fund", "etf"):
                return self._get_fund_dividend_history(symbol, start_year or 2000)
            if asset_type is not None and asset_type != "stock":
                logger.debug(
                    f"Skipping dividend history for non-stock asset: {symbol} ({asset_type})"
                )
                return []
            return self._get_a_share_dividend_history(symbol)
        if symbol.endswith(".HK"):
            if asset_type in ("fund", "etf"):
                logger.debug(
                    f"Skipping dividend history for HK-listed fund/ETF (no AKShare source): {symbol}"
                )
                return []
            if asset_type is not None and asset_type != "stock":
                logger.debug(
                    f"Skipping dividend history for non-stock asset: {symbol} ({asset_type})"
                )
                return []
            return self._get_hk_dividend_history(symbol)
        logger.warning(f"Dividend history not supported for symbol: {symbol}")
        return []


class THSDataSource:
    _instance = None
    _initialized = False
    # Stored in the DB ``source`` column for fetched prices.
    _source_name = "ths"

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self.login_status: int | None = None
        self._initialized = True

    def _ensure_login(self) -> None:
        """Login on the first THS API call instead of at import time."""
        if self.login_status != 0:
            self._login()

    def _login(self) -> int:
        """Login to THS using the iFinD credentials from the repo root .env."""
        if not IFIND_SDK_AVAILABLE:
            logger.error("iFinDPy SDK is not available; THS login skipped")
            self.login_status = -1
            return self.login_status
        user = _ENV.get("IFIND_USER")
        password = _ENV.get("IFIND_PASSWORD")
        if not user or not password:
            logger.error(
                "Missing IFIND_USER / IFIND_PASSWORD in .env; THS login skipped"
            )
            self.login_status = -1
            return self.login_status
        self.login_status = THS_iFinDLogin(user, password)
        match self.login_status:
            case 0:
                logger.info("THS logins successfully")
            case -201:
                logger.warning("THS logins again")
            case _:
                logger.error(f"THS login failed: {self.login_status}")
        return self.login_status

    def _reconnect_if_needed(self, error_code: int) -> bool:
        """Reconnect to THS if connection is lost.

        This method attempts to reconnect for any non-zero error code,
        as THS API may return various error codes when disconnected.

        Args:
            error_code: The error code from THS API call.

        Returns:
            True if reconnected successfully, False otherwise.
        """
        if error_code != 0:
            logger.warning(f"THS API error (code: {error_code}), attempting to reconnect...")
            login_status = self._login()
            if login_status == 0:
                logger.info("THS reconnected successfully")
                return True
            else:
                logger.error(f"THS reconnection failed with status: {login_status}")
                return False
        return False

    def _report_period_window(self, as_of_date: date) -> list[str]:
        """Get the quarter-end report-period labels to scan for one query date.

        The window runs from two years before to one year after ``as_of_date``.
        The forward part matters for Hong Kong listings: THS labels every
        annual report with 12/31 of the calendar year in which the fiscal year
        ends, so a report published before ``as_of_date`` can carry a label
        dated after it (3818.HK's fiscal year ending 2026-03-31 is stored under
        20261231 and was published on 2026-06-24). Whether a label is usable is
        decided by its disclosure date, never by the label itself.

        Args:
            as_of_date: The reference date.

        Returns:
            Report-period labels in YYYYMMDD form, most recent first.

        Example:
            >>> THSDataSource()._report_period_window(date(2026, 6, 30))[:3]
            ['20271231', '20270930', '20270630']
        """
        labels = []
        for year in range(as_of_date.year + 1, as_of_date.year - 3, -1):
            for month, day in ((12, 31), (9, 30), (6, 30), (3, 31)):
                labels.append(date(year, month, day).strftime("%Y%m%d"))
        return labels

    @staticmethod
    def _quarter_labels_ending_at(period: str, count: int) -> list[str]:
        """Get ``count`` consecutive quarter-end labels ending at ``period``.

        Args:
            period: Anchor label in YYYYMMDD form, e.g. "20260630".
            count: Number of quarter-end labels to return.

        Returns:
            Labels in YYYYMMDD form, most recent first.

        Example:
            >>> THSDataSource._quarter_labels_ending_at("20260331", 4)
            ['20260331', '20251231', '20250930', '20250630']
        """
        year = int(period[0:4])
        month = int(period[4:6])
        labels = []
        for _ in range(count):
            day = {3: 31, 6: 30, 9: 30, 12: 31}[month]
            labels.append(date(year, month, day).strftime("%Y%m%d"))
            month -= 3
            if month <= 0:
                month += 12
                year -= 1
        return labels

    def _disclosure_deadline(
        self,
        symbol: str,
        report_date: str,
        hk_stock_info: dict[str, dict[str, object]],
    ) -> date:
        """Get the statutory disclosure deadline for a report period.

        Reporting rules (both A-share and HK):
        - Q1 (3/31): Apr 30 of the same year
        - Semi-annual (6/30): Aug 31 of the same year
        - Q3 (9/30): Oct 31 of the same year
        - Annual (12/31): A-share -> Apr 30 of the following year;
          HK -> Mar 31 of the following year

        The market rule is chosen per stock: HK stocks and A+H dual-listed
        A-shares use the HK deadlines; other A-shares use the A-share
        deadlines. A+H status is resolved from the HK stock info cache
        (``a_share_symbol`` reverse lookup).

        Args:
            symbol: Stock symbol (normalized THS format, e.g. "600036.SH").
            report_date: Report date in format YYYYMMDD.
            hk_stock_info: HK stock info cache mapping HK symbols to dicts
                with ``a_share_symbol`` keys.

        Returns:
            The statutory disclosure deadline date.
        """
        report = date(
            int(report_date[0:4]),
            int(report_date[4:6]),
            int(report_date[6:8]),
        )
        year, month = report.year, report.month

        # Q1 / semi-annual / Q3 deadlines are identical in both markets
        if month == 3:
            return date(year, 4, 30)
        if month == 6:
            return date(year, 8, 31)
        if month == 9:
            return date(year, 10, 31)

        # Annual report (12/31): HK rule is stricter (Mar 31 vs Apr 30)
        uses_hk_rules = symbol.endswith(".HK") or any(
            info.get("a_share_symbol") == symbol
            for info in hk_stock_info.values()
        )
        if uses_hk_rules:
            return date(year + 1, 3, 31)
        return date(year + 1, 4, 30)

    def _fetch_period_facts(
        self,
        symbols: list[str],
        periods: list[str],
        retry: bool = True,
    ) -> dict[str, dict[str, dict[str, float | str | None]]]:
        """Fetch net income, equity and disclosure date for many symbols at once.

        One THS call per report period covers every symbol and all three
        indicators, so the call count depends on the period window only, not on
        how many symbols are queried.

        Args:
            symbols: Normalized THS symbols, e.g. ["600036.SH", "0700.HK"].
            periods: Report-period labels in YYYYMMDD form.
            retry: Whether to retry with reconnection on failure.

        Returns:
            ``{period: {symbol: {"ni", "equity", "disclosure_date"}}}``. Cells
            THS has no data for are ``None``; periods whose call failed map to
            an empty dict.
        """
        facts: dict[str, dict[str, dict[str, float | str | None]]] = {}
        symbols_str = ",".join(symbols)
        for period in periods:
            result = self._query_basic_data(
                symbols_str,
                "ni_attr_to_cs;regular_report_actual_dd;equity_belong_to_parent",
                f"{period},1,CNY;{period};{period},1,CNY",
            )
            if result.errorcode != 0:
                if retry and self._reconnect_if_needed(result.errorcode):
                    return self._fetch_period_facts(symbols, periods, retry=False)
                logger.warning(
                    f"Failed to fetch report facts for period {period}: "
                    f"{result.errmsg}"
                )
                facts[period] = {}
                continue
            facts[period] = self._parse_period_facts(result.data)
        return facts

    @staticmethod
    def _parse_period_facts(df: pd.DataFrame) -> dict[str, dict[str, float | str | None]]:
        """Convert one period's THS frame into ``{symbol: {ni, equity, disclosure_date}}``."""
        parsed: dict[str, dict[str, float | str | None]] = {}
        for _, row in df.iterrows():
            symbol = row.get("thscode")
            if symbol is None:
                continue
            parsed[symbol] = {
                "ni": THSDataSource._to_float(row.get("ni_attr_to_cs")),
                "equity": THSDataSource._to_float(row.get("equity_belong_to_parent")),
                "disclosure_date": THSDataSource._to_text(
                    row.get("regular_report_actual_dd")
                ),
            }
        return parsed

    @staticmethod
    def _to_float(value) -> float | None:
        """Convert a THS cell to ``float``, mapping missing values to ``None``."""
        if value is None or pd.isna(value):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _to_text(value) -> str | None:
        """Convert a THS cell to a stripped string, mapping missing values to ``None``."""
        if value is None or pd.isna(value):
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _parse_disclosure_date(value) -> date | None:
        """Parse a THS disclosure date (YYYYMMDD text) into a ``date``.

        Args:
            value: Raw THS cell, e.g. "20260812"; ``None`` when unpublished.

        Returns:
            The disclosure date, or ``None`` when the cell carries no date.

        Example:
            >>> THSDataSource._parse_disclosure_date("20260812")
            datetime.date(2026, 8, 12)
        """
        text = THSDataSource._to_text(value)
        if text is None:
            return None
        if text.endswith(".0"):
            text = text[:-2]
        if len(text) != 8 or not text.isdigit():
            return None
        return date(int(text[0:4]), int(text[4:6]), int(text[6:8]))

    def _period_known_date(
        self,
        symbol: str,
        period: str,
        facts: dict[str, dict[str, dict[str, float | str | None]]],
        hk_stock_info: dict[str, dict[str, object]],
    ) -> date | None:
        """Get the date from which ``period``'s data for ``symbol`` is public.

        THS's actual disclosure date decides it. For A+H dual-listed Hong Kong
        stocks the A-share disclosure date counts too and the earlier of the
        two wins, because the underlying report becomes public with the first
        announcement (HK filings often carry no Q3 date at all). When THS has
        data but no disclosure date, the statutory deadline is used instead:
        that can only delay adoption, never leak a report published after the
        query date.

        Args:
            symbol: Stock symbol (normalized THS format).
            period: Report-period label in YYYYMMDD form.
            facts: Period facts from :meth:`_fetch_period_facts`.
            hk_stock_info: HK stock info cache (for A+H disclosure dates).

        Returns:
            The date the period became public, or ``None`` when there is no
            data for it.
        """
        entries = facts.get(period, {})
        dates = []
        own = self._parse_disclosure_date(
            entries.get(symbol, {}).get("disclosure_date")
        )
        if own is not None:
            dates.append(own)

        a_share_symbol = hk_stock_info.get(symbol, {}).get("a_share_symbol")
        if a_share_symbol:
            counterpart = self._parse_disclosure_date(
                entries.get(a_share_symbol, {}).get("disclosure_date")
            )
            if counterpart is not None:
                dates.append(counterpart)

        if dates:
            return min(dates)

        entry = entries.get(symbol, {})
        if entry.get("ni") is not None or entry.get("equity") is not None:
            logger.warning(
                f"No disclosure date for {symbol} period {period}; "
                f"falling back to the statutory deadline"
            )
            return self._disclosure_deadline(symbol, period, hk_stock_info)
        return None

    def _latest_published_period(
        self,
        symbol: str,
        facts: dict[str, dict[str, dict[str, float | str | None]]],
        hk_stock_info: dict[str, dict[str, object]],
        as_of_date: date,
    ) -> str | None:
        """Get the most recently published report period for one symbol.

        Args:
            symbol: Stock symbol (normalized THS format).
            facts: Period facts from :meth:`_fetch_period_facts`.
            hk_stock_info: HK stock info cache (for A+H disclosure dates).
            as_of_date: The reference date; periods published after it are
                ignored.

        Returns:
            Report-period label in YYYYMMDD form, or ``None`` when no period
            was published by ``as_of_date``.
        """
        best_period = None
        best_key: tuple[date, str] | None = None
        for period, entries in facts.items():
            entry = entries.get(symbol)
            if entry is None:
                continue
            if entry.get("ni") is None and entry.get("equity") is None:
                continue
            known = self._period_known_date(symbol, period, facts, hk_stock_info)
            if known is None or known > as_of_date:
                continue
            key = (known, period)
            if best_key is None or key > best_key:
                best_key = key
                best_period = period
        return best_period

    def _published_fact(
        self,
        symbol: str,
        period: str,
        facts: dict[str, dict[str, dict[str, float | str | None]]],
        hk_stock_info: dict[str, dict[str, object]],
        as_of_date: date,
        key: str,
    ) -> float | None:
        """Read one fact of ``period`` when that period was published by ``as_of_date``."""
        known = self._period_known_date(symbol, period, facts, hk_stock_info)
        if known is None or known > as_of_date:
            return None
        value = facts.get(period, {}).get(symbol, {}).get(key)
        return value if isinstance(value, float) else None

    def _ttm_net_income(
        self,
        symbol: str,
        facts: dict[str, dict[str, dict[str, float | str | None]]],
        hk_stock_info: dict[str, dict[str, object]],
        as_of_date: date,
    ) -> float:
        """Get trailing-12-month net income attributable to parent for one symbol.

        THS only provides single-quarter net income for companies that publish
        quarterly reports, so the past-year NI is computed from the
        period-cumulative indicator ``ni_attr_to_cs`` (归母净利润, cumulative
        within the fiscal year), using only periods published by ``as_of_date``:

        - Latest published report is a fiscal-year end (12/31 label): it already
          covers 12 months, so TTM = C(latest).
        - Otherwise: TTM = C(latest) + C(previous fiscal-year end) - C(same
          period one year earlier).

        Args:
            symbol: Stock symbol (normalized THS format).
            facts: Period facts from :meth:`_fetch_period_facts`.
            hk_stock_info: HK stock info cache (for A+H disclosure dates).
            as_of_date: The reference date.

        Returns:
            Trailing-12-month net income in CNY; 0.0 if unavailable.
        """
        latest = self._latest_published_period(symbol, facts, hk_stock_info, as_of_date)
        if latest is None:
            return 0.0
        latest_val = self._published_fact(
            symbol, latest, facts, hk_stock_info, as_of_date, "ni"
        )
        if latest_val is None:
            return 0.0

        latest_date = date(int(latest[0:4]), int(latest[4:6]), int(latest[6:8]))
        if latest_date.month == 12:
            return latest_val

        same_period = latest_date.replace(year=latest_date.year - 1).strftime("%Y%m%d")
        same_val = self._published_fact(
            symbol, same_period, facts, hk_stock_info, as_of_date, "ni"
        )
        if same_val is None:
            return latest_val if latest_val > 0 else 0.0

        # Previous fiscal-year end (12/31 label) before the latest report.
        fy_end_val = None
        for period in sorted(facts, reverse=True):
            if period >= latest or int(period[4:6]) != 12:
                continue
            value = self._published_fact(
                symbol, period, facts, hk_stock_info, as_of_date, "ni"
            )
            if value is not None:
                fy_end_val = value
                break
        if fy_end_val is None:
            return latest_val if latest_val > 0 else 0.0

        return latest_val + fy_end_val - same_val

    def _resolve_report_dates_for_symbol(
        self,
        symbol: str,
        facts: dict[str, dict[str, dict[str, float | str | None]]],
        hk_stock_info: dict[str, dict[str, object]],
        as_of_date: date,
    ) -> list[str]:
        """Get the 4 quarter-end labels ending at the symbol's latest published period.

        Anchoring on the disclosure date keeps the window on reports that were
        actually public at ``as_of_date``. Labels inside the window that carry
        no data (e.g. quarterly labels of a semi-annual reporter) are kept and
        simply contribute nothing.

        Args:
            symbol: Stock symbol (normalized THS format).
            facts: Period facts from :meth:`_fetch_period_facts`.
            hk_stock_info: HK stock info cache (for A+H disclosure dates).
            as_of_date: The reference date.

        Returns:
            4 labels in YYYYMMDD form, most recent first; empty when no report
            period was published by ``as_of_date``.
        """
        anchor = self._latest_published_period(symbol, facts, hk_stock_info, as_of_date)
        if anchor is None:
            return []
        return self._quarter_labels_ending_at(anchor, 4)

    def _sum_dividends_over_window(self, symbol: str, report_dates: list[str]) -> float:
        """Sum the before-tax dividend per share over the given report periods.

        Args:
            symbol: Stock symbol (normalized THS format).
            report_dates: Report-period labels in YYYYMMDD form.

        Returns:
            Sum of the per-period dividends; periods without data count as 0.
        """
        total = 0.0
        for report_date in report_dates:
            total += self._get_dividend_before_tax(symbol, report_date)
        return total

    @staticmethod
    def _with_dual_listed_a_shares(
        symbols: list[str],
        hk_stock_info: dict[str, dict[str, object]],
    ) -> list[str]:
        """Append the A-share counterparts of dual-listed HK symbols.

        The A-shares are queried in the same batched call so their disclosure
        dates are available without extra requests.

        Args:
            symbols: Normalized THS symbols.
            hk_stock_info: HK stock info cache mapping HK symbols to dicts with
                an ``a_share_symbol`` key.

        Returns:
            The input symbols plus any A-share counterpart not already present.
        """
        extended = list(symbols)
        for symbol in symbols:
            a_share_symbol = hk_stock_info.get(symbol, {}).get("a_share_symbol")
            if a_share_symbol and a_share_symbol not in extended:
                extended.append(a_share_symbol)
        return extended

    def _is_a_share(self, symbol: str) -> bool:
        """Check if symbol is A-share (ends with .SH, .SZ, or .BJ).

        Args:
            symbol: Stock symbol.

        Returns:
            True if A-share, False otherwise.
        """
        return symbol.endswith((".SH", ".SZ", ".BJ"))

    def _is_hk_stock(self, symbol: str) -> bool:
        """Check if symbol is Hong Kong stock (ends with .HK).

        Args:
            symbol: Stock symbol.

        Returns:
            True if HK stock, False otherwise.
        """
        return symbol.endswith(".HK")

    def _normalize_symbols(self, symbols: list[str]) -> tuple[dict[str, str], list[str]]:
        """Normalize HK stock symbols for the THS API and map them back to originals.

        THS expects HK symbols in 4-digit form, e.g. 00941.HK -> 0941.HK.

        Args:
            symbols: List of original symbols (e.g. ["600036.SH", "00941.HK"]).

        Returns:
            Tuple of (symbol_mapping, normalized_symbols) where symbol_mapping
            maps each normalized symbol back to its original symbol.
        """
        symbol_mapping = {}
        normalized_symbols = []
        for symbol in symbols:
            if len(symbol) == 8 and symbol.endswith(".HK"):
                normalized = symbol.removeprefix("0")
                symbol_mapping[normalized] = symbol
                normalized_symbols.append(normalized)
            else:
                symbol_mapping[symbol] = symbol
                normalized_symbols.append(symbol)
        return symbol_mapping, normalized_symbols

    def _load_hk_stock_cache(self) -> dict[str, dict[str, object]]:
        """Load HK stock info cache (red chip / A+H dual-listing status) from file.

        The cache maps normalized HK symbols (e.g., "0941.HK") to dicts with
        keys: symbol, is_red_chip, is_dual_listed, a_share_symbol.

        Returns:
            Dict mapping symbol to stock info, or empty dict if the file is
            missing or unreadable.
        """
        try:
            with open(HK_STOCK_CACHE_FILE, encoding="utf-8") as f:
                cache = json.load(f)
            logger.info("Loaded HK stock cache with %d entries", len(cache))
            return cache
        except (OSError, json.JSONDecodeError) as e:
            logger.warning("Failed to load HK stock cache: %s", e)
            return {}

    def _save_hk_stock_cache(self, cache: dict[str, dict[str, object]]) -> None:
        """Persist HK stock info cache to file (atomic write).

        Writes to a sibling ``.json.tmp`` file and renames it into place so a
        crash mid-write cannot corrupt the existing cache.

        Args:
            cache: Full cache dict to write.
        """
        try:
            HK_STOCK_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = HK_STOCK_CACHE_FILE.with_suffix(".json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False, indent=2)
            tmp.replace(HK_STOCK_CACHE_FILE)
            logger.info("Saved HK stock cache with %d entries", len(cache))
        except (OSError, TypeError) as e:
            logger.warning("Failed to save HK stock cache: %s", e)

    def _classify_hk_stock_via_ai(
        self, symbol: str
    ) -> dict[str, object] | None:
        """Classify a single HK stock as red chip / A+H dual-listed via the AI agent client.

        Args:
            symbol: Normalized HK symbol, e.g. "0941.HK".

        Returns:
            Dict with keys ``symbol``, ``is_red_chip``, ``is_dual_listed`` and
            ``a_share_symbol``; or ``None`` if the AI call, parsing or
            validation fails (caller falls back to no-tax-adjustment).
        """
        code = symbol.removesuffix(".HK")
        padded_code = code.zfill(5)

        system_prompt = (
            "You are a financial-data assistant specialized in companies listed "
            "on the Hong Kong Stock Exchange. For the HK stock identified by the "
            "user, determine two binary facts and (when applicable) a mainland "
            "A-share symbol:\n"
            "1. is_red_chip: true if the company is a 'red chip' stock (红筹股) "
            "— a HK-listed company with mainland Chinese state-owned / central "
            "SOE controlling background but registered outside mainland China "
            "(e.g. in the Cayman Islands, Bermuda, or Hong Kong). Pure H-shares "
            "(registered in mainland China) are NOT red chips; neither are "
            "private-sector companies with no state-owned background.\n"
            "2. is_dual_listed: true if the same issuer is also listed on the "
            "mainland A-share market (Shanghai .SH or Shenzhen .SZ).\n"
            "3. a_share_symbol: when is_dual_listed is true, the A-share symbol "
            "in the form 'NNNNNN.SH' or 'NNNNNN.SZ' (6 digits + exchange "
            "suffix). Otherwise null.\n\n"
            "Reply with ONLY a JSON object, no markdown, no explanation, in "
            "this exact shape:\n"
            '{"is_red_chip": <bool>, "is_dual_listed": <bool>, '
            '"a_share_symbol": "<string or null>"}'
        )
        user_prompt = (
            f"HK stock symbol: {symbol} (code {code}, also written "
            f"{padded_code}.HK)"
        )

        try:
            result = ai_agent_client.chat_json(system_prompt, user_prompt)
        except Exception as e:
            logger.warning(f"AI classification failed for {symbol}: {e}")
            return None

        if not isinstance(result, dict):
            logger.warning(f"AI returned non-dict for {symbol}: {result!r}")
            return None

        is_red_chip = bool(result.get("is_red_chip", False))
        is_dual_listed = bool(result.get("is_dual_listed", False))
        a_share_symbol = result.get("a_share_symbol")
        if a_share_symbol is not None:
            a_share_symbol = str(a_share_symbol).strip().upper()
            if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", a_share_symbol):
                logger.warning(
                    f"AI returned malformed a_share_symbol for {symbol}: "
                    f"{a_share_symbol!r}; treating as not dual-listed"
                )
                is_dual_listed = False
                a_share_symbol = None

        return {
            "symbol": symbol,
            "is_red_chip": is_red_chip,
            "is_dual_listed": is_dual_listed,
            "a_share_symbol": a_share_symbol,
        }

    def _resolve_hk_stock_info(
        self, normalized_symbols: list[str]
    ) -> dict[str, dict[str, object]]:
        """Return HK stock info for the given normalized symbols.

        Reads from the on-disk cache (:data:`HK_STOCK_CACHE_FILE`). Any symbol
        missing from the cache is classified via the AI agent client
        (:func:`ai_agent_client`) and the new entries are persisted back to
        the cache file so subsequent runs skip the AI call. Symbols whose
        classification fails are NOT cached (so the next run can retry) and
        are simply absent from the returned dict, which causes the caller to
        fall back to no tax adjustment (the existing default for unknown HK
        stocks).

        Args:
            normalized_symbols: Normalized HK symbols, e.g. ["0941.HK", "0700.HK"].

        Returns:
            Dict mapping each known symbol to its info dict (keys: symbol,
            is_red_chip, is_dual_listed, a_share_symbol). Missing symbols are
            omitted.
        """
        if not normalized_symbols:
            return self._load_hk_stock_cache()

        cache = self._load_hk_stock_cache()
        missing = [s for s in normalized_symbols if s not in cache]
        if not missing:
            return cache

        if not ai_agent_client.is_configured:
            logger.warning(
                f"DEEPSEEK_API_KEY not configured; skipping AI classification "
                f"for {len(missing)} missing HK symbols: {missing}"
            )
            return cache

        new_entries: dict[str, dict[str, object]] = {}
        for symbol in missing:
            info = self._classify_hk_stock_via_ai(symbol)
            if info is not None:
                new_entries[symbol] = info

        if new_entries:
            cache.update(new_entries)
            self._save_hk_stock_cache(cache)
            logger.info(
                "Added %d new HK stock cache entries via AI", len(new_entries)
            )
        else:
            logger.warning(
                f"AI classification produced no new entries for {missing}"
            )

        return cache

    def _query_basic_data(self, symbols: str, indicators: str, params: str | None):
        """Call the THS basic-data API (``THS_BD``) and return its result object.

        The result exposes ``errorcode`` / ``errmsg`` / ``data`` like the THS
        SDK. Subclasses override this primitive to swap the transport while
        reusing all parsing logic (see :class:`IFindHTTPDataSource`).
        """
        if not IFIND_SDK_AVAILABLE:
            return SimpleNamespace(
                errorcode=-1,
                errmsg="iFinDPy SDK is not available",
                data=pd.DataFrame(),
            )
        self._ensure_login()
        return THS_BD(symbols, indicators, params)

    def _query_history_quotes(
        self,
        symbol: str,
        indicators: str,
        params: str,
        start_date: str,
        end_date: str,
    ):
        """Call the THS history-quote API (``THS_HQ``) and return its result object."""
        if not IFIND_SDK_AVAILABLE:
            return SimpleNamespace(
                errorcode=-1,
                errmsg="iFinDPy SDK is not available",
                data=pd.DataFrame(),
            )
        self._ensure_login()
        return THS_HQ(symbol, indicators, params, start_date, end_date)

    def _get_dividend_or_none(self, symbol: str, report_date: str, retry: bool = True) -> float | None:
        """Get dividend per share before tax for a report date, excluding special dividends.

        Unlike :meth:`_get_dividend_before_tax` (which collapses "no data" to
        0.0), this returns ``None`` when the report period's dividend data
        cannot be read at all (report not published yet, or THS error), so
        callers can distinguish "published with zero dividend" from "no data
        yet".

        Args:
            symbol: Stock symbol.
            report_date: Report date in format YYYYMMDD.
            retry: Whether to retry with reconnection on failure.

        Returns:
            Dividend per share before tax, excluding special dividends;
            ``None`` if the data cannot be read.
        """
        # "BB" for original currency
        ths_result = self._query_basic_data(
            symbol, "divi_per_share_btax_exspecial", f"{report_date},BB"
        )
        if ths_result.errorcode != 0:
            if retry and self._reconnect_if_needed(ths_result.errorcode):
                return self._get_dividend_or_none(symbol, report_date, retry=False)
            logger.warning(
                f"Failed to get dividend for {symbol} on {report_date}: {ths_result.errmsg}"
            )
            return None

        try:
            # THS_BD returns a DataFrame with columns like:
            # thscode | dividend_per_share_before_tax
            # 600036.SH | 2.016
            df = ths_result.data

            # Find the dividend column (column name matches the indicator)
            if "divi_per_share_btax_exspecial" not in df.columns:
                logger.warning(f"Unexpected THS_BD result format for {symbol}: {df}")
                return None
            value = df["divi_per_share_btax_exspecial"].iloc[0]
            # None / NaN means the report period has no published data yet
            if value is None or (isinstance(value, float) and pd.isna(value)):
                return None
            return float(value)
        except (IndexError, ValueError, TypeError, KeyError) as e:
            logger.warning(f"Failed to parse dividend for {symbol} on {report_date}: {e}")
            return None

    def _get_dividend_before_tax(self, symbol: str, report_date: str, retry: bool = True) -> float:
        """Get dividend per share before tax for a given report date, excluding special dividends.

        Args:
            symbol: Stock symbol.
            report_date: Report date in format YYYYMMDD.
            retry: Whether to retry with reconnection on failure.

        Returns:
            Dividend per share before tax, excluding special dividends, or 0.0 if failed.
        """
        value = self._get_dividend_or_none(symbol, report_date, retry=retry)
        return value if value is not None else 0.0

    def get_dividend_after_tax_past_year(
        self,
        symbols: list[str],
        as_of_date: date,
        hkd_cny_rate: float,
    ) -> list[tuple[str, float]]:
        """Calculate after-tax dividend for the past year for given symbols, excluding special dividends.

        For each symbol:
        1. A-share: after-tax dividend = before-tax dividend
        2. HK red chip: after-tax dividend = before-tax dividend * 0.9
        3. HK non-red-chip with A+H dual-listing:
           after-tax dividend = A-share before-tax dividend / hkd_cny_rate * 0.9
        4. HK non-red-chip without A+H dual-listing:
           after-tax dividend = before-tax dividend

        HK red chip / A+H dual-listing status is read from
        data/hk_stock_cache.json. HK symbols missing from the cache are
        classified via the AI agent client (DeepSeek V4 Flash) and the results
        are persisted to the cache for future runs. Symbols whose
        classification fails fall back to no tax adjustment.

        The past-year window is the 4 quarter-end labels ending at the latest
        report period published by ``as_of_date`` (THS's actual disclosure
        date), so a report counts as soon as it is out and never before it was
        public.

        Args:
            symbols: List of stock symbols.
            as_of_date: Reference date for calculating past year dividends.
            hkd_cny_rate: HKD to CNY exchange rate.

        Returns:
            List of tuples (symbol, after_tax_dividend).
        """
        # Normalize symbols for the THS API (00941.HK -> 0941.HK)
        symbol_mapping, normalized_symbols = self._normalize_symbols(symbols)
        if not normalized_symbols:
            return []

        # Load HK stock info from cache; resolve missing HK entries via the
        # AI agent client and persist new entries back to the cache file.
        hk_symbols = [s for s in normalized_symbols if self._is_hk_stock(s)]
        hk_stock_info = self._resolve_hk_stock_info(hk_symbols)

        # Dual-listed A-shares are queried as well: their disclosure dates
        # stand in for HK filings that carry none (e.g. Q3 reports).
        facts = self._fetch_period_facts(
            self._with_dual_listed_a_shares(normalized_symbols, hk_stock_info),
            self._report_period_window(as_of_date),
        )

        results = []

        for normalized_symbol in normalized_symbols:
            original_symbol = symbol_mapping[normalized_symbol]
            # Sum before-tax dividend over the 4 periods published by as_of_date
            window = self._resolve_report_dates_for_symbol(
                normalized_symbol, facts, hk_stock_info, as_of_date
            )
            total_dividend_before_tax = self._sum_dividends_over_window(
                normalized_symbol, window
            )

            # Calculate after-tax dividend based on stock category
            if self._is_a_share(normalized_symbol):
                # A-share: no tax adjustment
                after_tax_dividend = total_dividend_before_tax
            elif self._is_hk_stock(normalized_symbol):
                info = hk_stock_info.get(normalized_symbol, {})
                is_red_chip = info.get("is_red_chip", False)
                is_dual_listed = info.get("is_dual_listed", False)
                a_share_symbol = info.get("a_share_symbol")

                if is_red_chip:
                    # Red chip: apply 10% tax
                    after_tax_dividend = total_dividend_before_tax * 0.9
                elif is_dual_listed and a_share_symbol:
                    # Non-red-chip with A+H dual-listing:
                    # Get A-share dividend, convert to HKD, then apply 10% tax
                    a_share_window = self._resolve_report_dates_for_symbol(
                        a_share_symbol, facts, hk_stock_info, as_of_date
                    )
                    a_share_dividend = self._sum_dividends_over_window(
                        a_share_symbol, a_share_window
                    )
                    after_tax_dividend = (a_share_dividend / hkd_cny_rate) * 0.9
                else:
                    # Non-red-chip without A+H dual-listing: no tax adjustment
                    after_tax_dividend = total_dividend_before_tax
            else:
                # Unknown category, treat as no tax adjustment
                logger.warning(f"Unknown stock category for {normalized_symbol}, treating as no tax")
                after_tax_dividend = total_dividend_before_tax

            # Return result with original symbol (not normalized)
            results.append((original_symbol, after_tax_dividend))
            logger.debug(
                f"Symbol: {original_symbol}, Window: {window}, "
                f"Before tax: {total_dividend_before_tax}, "
                f"After tax: {after_tax_dividend}"
            )

        return results

    def _fetch_total_shares(
        self,
        symbols: list[str],
        as_of_date: date,
        retry: bool = True,
    ) -> dict[str, float] | None:
        """Get total shares outstanding per symbol on ``as_of_date``.

        Args:
            symbols: Normalized THS symbols.
            as_of_date: The query date.
            retry: Whether to retry with reconnection on failure.

        Returns:
            ``{symbol: total_shares}`` with 0.0 for symbols THS has no value
            for, or ``None`` when the call failed.
        """
        result = self._query_basic_data(
            ",".join(symbols), "total_shares", as_of_date.strftime("%Y-%m-%d")
        )
        if result.errorcode != 0:
            if retry and self._reconnect_if_needed(result.errorcode):
                return self._fetch_total_shares(symbols, as_of_date, retry=False)
            logger.error(f"Failed to get total shares: {result.errmsg}")
            return None

        shares = {}
        for _, row in result.data.iterrows():
            value = self._to_float(row.get("total_shares"))
            shares[row.get("thscode")] = value if value is not None else 0.0
        return shares

    def get_stock_financials(
        self,
        symbols: list[str],
        as_of_date: date,
        retry: bool = True,
    ) -> dict[str, dict[str, float]]:
        """Fetch stock financial indicators from THS as of a given date.

        All values are in CNY. If CNY is not the original currency, THS converts
        the value to CNY.

        ``as_of_date`` is point-in-time: only report periods whose actual
        disclosure date is on or before it are used, so a report counts as soon
        as it is published and never before it was public. Net income and
        equity therefore come from the same report period, while total shares
        are read on ``as_of_date`` itself.

        ni_to_parent is the trailing-12-month (TTM) net income attributable to
        parent, computed by :meth:`_ttm_net_income` from the period-cumulative
        ``ni_attr_to_cs`` indicator. This works for both quarterly reporters and
        companies that publish only annual and semi-annual reports (for which
        THS has no single-quarter data).

        Args:
            symbols: List of stock symbols.
            as_of_date: The query date.
            retry: Whether to retry with reconnection on failure.

        Returns:
            Dict mapping original symbol to dict with keys:
            total_shares, ni_to_parent, equity_to_parent.
            All values are in CNY.

        Example:
            >>> THSDataSource().get_stock_financials(["600036.SH"], date(2026, 6, 30))
            {'600036.SH': {'total_shares': 25219845601.0, 'ni_to_parent': 150747000000.0, 'equity_to_parent': 1282355000000.0}}
        """
        # Normalize symbols for the THS API (00941.HK -> 0941.HK)
        symbol_mapping, normalized_symbols = self._normalize_symbols(symbols)
        if not normalized_symbols:
            return {}

        hk_symbols = [s for s in normalized_symbols if self._is_hk_stock(s)]
        hk_stock_info = self._resolve_hk_stock_info(hk_symbols)

        # Dual-listed A-shares are queried as well: their disclosure dates
        # stand in for HK filings that carry none (e.g. Q3 reports).
        facts = self._fetch_period_facts(
            self._with_dual_listed_a_shares(normalized_symbols, hk_stock_info),
            self._report_period_window(as_of_date),
            retry=retry,
        )

        total_shares = self._fetch_total_shares(
            normalized_symbols, as_of_date, retry=retry
        )
        if total_shares is None:
            return {}

        result = {}
        for symbol in normalized_symbols:
            latest = self._latest_published_period(
                symbol, facts, hk_stock_info, as_of_date
            )
            equity = (
                self._published_fact(
                    symbol, latest, facts, hk_stock_info, as_of_date, "equity"
                )
                if latest is not None
                else None
            )
            result[symbol_mapping[symbol]] = {
                "total_shares": total_shares.get(symbol, 0.0),
                "ni_to_parent": self._ttm_net_income(
                    symbol, facts, hk_stock_info, as_of_date
                ),
                "equity_to_parent": equity if equity is not None else 0.0,
            }
        return result

    def fetch_historical_prices(
        self,
        symbol: str,
        asset_type: str,
        start_date: date,
        end_date: date,
        adjust: str = "",
        retry: bool = True,
    ) -> tuple[pd.DataFrame, str]:
        """
        Fetch historical daily close prices from THS（同花顺） Data API.
        Clean Prices for Chinese and HK Bonds(Compatible with Xueqiu)
        Args:
            symbol: Asset symbol (e.g., "000001.SZ", "00700.HK")
            asset_type: Asset type ("stock" or "etf" or "bond" or "index")
            start_date: Start date as datetime.date object
            end_date: End date as datetime.date object
            adjust: Adjustment type ("" for non-adjusted, "qfq" for forward-adjustment, "hfq" for backward-adjustment)
                    No adjustment is applied for bonds.
            retry: Whether to retry with reconnection on failure.

        Returns:
            Tuple of (DataFrame with historical price data containing 'date' and 'close' columns, source name)
        """

        start_str = start_date.strftime("%Y-%m-%d")
        end_str = end_date.strftime("%Y-%m-%d")
        # TongHuaShun API requires only 4 digits symbol for HK stocks
        # Remove the first 0 at prefix for HK stocks: 00941.HK -> 0941.HK
        if asset_type == "stock":
            _, (symbol,) = self._normalize_symbols([symbol]) 

        match adjust:
            case "":  # 不复权
                params = ""
            case "qfq":  # 前复权，分红再投
                params = "CPS:2;"  
            case "hfq":  # 后复权，分红再投
                params = "CPS:3;"  
            case _:  # 不复权
                params = ""
        
        match asset_type:
            case "bond":
                ths_result = self._query_history_quotes(
                    symbol, "close", "PriceType:2", start_str, end_str
                )
            case _:
                ths_result = self._query_history_quotes(
                    symbol, "close", params, start_str, end_str
                )
        
        if ths_result.errorcode != 0:
            if retry and self._reconnect_if_needed(ths_result.errorcode):
                return self.fetch_historical_prices(
                    symbol, asset_type, start_date, end_date, adjust, retry=False
                )
            logger.error(f"THS fetch historical prices failed: {ths_result.errmsg}")
            return pd.DataFrame(), ""

        if ths_result.data is None or ths_result.data.empty:
            logger.debug(f"No data returned from THS for {symbol} ({start_str}~{end_str})")
            return pd.DataFrame(), ""

        df = ths_result.data.rename(columns={"time": "date"})
        df["date"] = pd.to_datetime(df["date"]).dt.date
        df = df[(df["date"] >= start_date) & (df["date"] <= end_date)]
        return df[["date", "close"]], self._source_name

    def fetch_historical_daily(
        self,
        code: str,
        start_date: date,
        end_date: date,
        retry: bool = True,
    ) -> pd.DataFrame:
        """Fetch daily OHLCV bars from the THS_HD history API.

        Used by the gold data loader for codes such as "AU9999.SHG" and
        "518880.SH" where symbol conventions differ from THS_HQ. Amount is
        converted from CNY to 亿元 to match the seed CSV convention.

        Args:
            code: iFinD code (e.g. "AU9999.SHG", "518880.SH")
            start_date: Start date as datetime.date object
            end_date: End date as datetime.date object
            retry: Whether to retry with reconnection on failure.

        Returns:
            DataFrame with date/open/high/low/close/volume/amt columns,
            or an empty DataFrame when unavailable.
        """
        if not IFIND_SDK_AVAILABLE:
            logger.error(
                f"iFinDPy SDK is not available; cannot fetch daily bars for {code}"
            )
            return pd.DataFrame()
        fields = ";".join(DAILY_BAR_FIELDS)
        self._ensure_login()
        ths_result = THS_HD(
            code,
            fields,
            "",
            start_date.strftime("%Y-%m-%d"),
            end_date.strftime("%Y-%m-%d"),
        )

        if ths_result.errorcode != 0:
            if retry and self._reconnect_if_needed(ths_result.errorcode):
                return self.fetch_historical_daily(
                    code, start_date, end_date, retry=False
                )
            logger.error(
                f"THS fetch daily bars failed for {code}: {ths_result.errmsg}"
            )
            return pd.DataFrame()

        if ths_result.data is None or ths_result.data.empty:
            return pd.DataFrame()

        return normalize_daily_bars(ths_result.data, start_date, end_date)


class IFindHTTPDataSource(THSDataSource):
    """iFinD HTTP data source used when the local iFinDPy SDK is unavailable.

    The iFinD HTTP API (``quantapi.51ifind.com``) exposes the same data as the
    local SDK but only needs the ``IFIND_DATASOURCE_KEY`` refresh token from
    the repo root .env, so it works on platforms without an iFinDPy build
    (e.g. macOS).

    All report-window / dividend-tax / TTM logic is inherited from
    :class:`THSDataSource`; only the network primitives are replaced:

    - :meth:`_query_basic_data` -> ``POST /basic_data_service`` (``THS_BD``)
    - :meth:`_query_history_quotes` -> ``POST /cmd_history_quotation`` (``THS_HQ``)
    - :meth:`fetch_historical_daily` -> ``POST /cmd_history_quotation`` (``THS_HD``)
    """

    # Own singleton: THSDataSource.__new__ keys on cls._instance, so without
    # this attribute the subclass constructor would return the SDK singleton.
    _instance = None
    _source_name = "ifind_http"

    def __init__(self):
        if getattr(self, "_http_initialized", False):
            return
        super().__init__()
        self._access_token: str | None = None
        self._http_initialized = True

    @property
    def configured(self) -> bool:
        """True when the IFIND_DATASOURCE_KEY refresh token is present."""
        return bool(_ENV.get("IFIND_DATASOURCE_KEY"))

    # ------------------------------------------------------------------
    # HTTP plumbing
    # ------------------------------------------------------------------

    @staticmethod
    def _auth_headers(access_token: str) -> dict:
        return {
            "Content-Type": "application/json",
            "access_token": access_token,
            "ifindlang": "cn",
        }

    def _post_json(self, url: str, headers: dict, payload: dict) -> dict:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))

    def _get_access_token(self) -> str | None:
        """Fetch and cache an access token using IFIND_DATASOURCE_KEY."""
        key = _ENV.get("IFIND_DATASOURCE_KEY")
        if not key:
            logger.error(
                "Missing IFIND_DATASOURCE_KEY in .env; iFinD HTTP request skipped"
            )
            return None
        try:
            token = self._post_json(
                f"{IFIND_HTTP_BASE}/get_access_token",
                {"Content-Type": "application/json", "refresh_token": key},
                {},
            )
        except Exception as e:
            logger.error(f"iFinD HTTP get_access_token failed: {e}")
            return None
        if token.get("errorcode") != 0:
            logger.error(
                f"iFinD HTTP access_token failed (errorcode={token.get('errorcode')}): "
                f"{token.get('errmsg')}"
            )
            return None
        self._access_token = (token.get("data") or {}).get("access_token")
        if not self._access_token:
            logger.error("iFinD HTTP access_token response carries no token")
        return self._access_token

    def _request(self, endpoint: str, payload: dict) -> dict:
        """POST to an iFinD HTTP endpoint, refreshing a stale token once.

        Returns the raw JSON response. Network failures are logged and turned
        into ``{"errorcode": -1, ...}`` so callers never see an exception.
        """
        fresh_token = self._access_token is None
        access_token = self._access_token or self._get_access_token()
        if not access_token:
            return {
                "errorcode": -1,
                "errmsg": "iFinD HTTP access token unavailable",
            }

        try:
            result = self._post_json(
                f"{IFIND_HTTP_BASE}/{endpoint}",
                self._auth_headers(access_token),
                payload,
            )
        except Exception as e:
            logger.error(f"iFinD HTTP {endpoint} request failed: {e}")
            return {"errorcode": -1, "errmsg": str(e)}

        if result.get("errorcode") != 0:
            if not fresh_token:
                # A stale cached access token is the most common cause:
                # drop it, fetch a new one and retry once before giving up.
                logger.warning(
                    f"iFinD HTTP {endpoint} failed "
                    f"(errorcode={result.get('errorcode')}): {result.get('errmsg')}; "
                    f"refreshing access token"
                )
                self._access_token = None
                return self._request(endpoint, payload)
            logger.error(
                f"iFinD HTTP {endpoint} failed (errorcode={result.get('errorcode')}): "
                f"{result.get('errmsg')}"
            )
        return result

    # ------------------------------------------------------------------
    # Response conversion (same layout as the SDK results)
    # ------------------------------------------------------------------

    @staticmethod
    def _tables_to_frame(result: dict) -> pd.DataFrame:
        """Flatten a ``basic_data_service`` response into a THS_BD-like frame.

        Each table entry becomes one row with a ``thscode`` column plus one
        column per indicator (first value only).
        """
        rows = []
        for entry in result.get("tables") or []:
            row = {"thscode": entry.get("thscode")}
            for column, values in (entry.get("table") or {}).items():
                if isinstance(values, list):
                    row[column] = values[0] if values else None
                else:
                    row[column] = values
            rows.append(row)
        return pd.DataFrame(rows)

    @staticmethod
    def _history_tables_to_frame(result: dict) -> pd.DataFrame:
        """Flatten a history-quote response into a THS_HQ-like frame.

        Carries the ``time`` column (renamed to ``date`` by the caller) and
        one column per indicator.
        """
        frames = []
        for entry in result.get("tables") or []:
            times = entry.get("time")
            if not times:
                continue
            data = {"time": times}
            data.update(entry.get("table") or {})
            frame = pd.DataFrame(data)
            frame["thscode"] = entry.get("thscode")
            frames.append(frame)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    @staticmethod
    def _parse_history_params(params: str) -> dict:
        """Convert THS_HQ style params (``CPS:2;``) into HTTP ``functionpara``."""
        functionpara = {}
        for item in (params or "").split(";"):
            item = item.strip()
            if not item or ":" not in item:
                continue
            key, value = item.split(":", 1)
            functionpara[key.strip()] = value.strip()
        return functionpara

    # ------------------------------------------------------------------
    # Transport overrides (same result contract as the SDK methods)
    # ------------------------------------------------------------------

    def _ensure_login(self) -> None:
        """The HTTP API authenticates per request; no session login is needed."""

    def _reconnect_if_needed(self, error_code: int) -> bool:
        """The HTTP API has no persistent session to reconnect."""
        return False

    def _query_basic_data(self, symbols: str, indicators: str, params: str | None):
        """``THS_BD`` over HTTP: ``POST /basic_data_service``."""
        indicator_list = [name for name in indicators.split(";") if name]
        param_groups = params.split(";") if params else []
        indipara = []
        for index, indicator in enumerate(indicator_list):
            raw = param_groups[index] if index < len(param_groups) else ""
            indiparams = raw.split(",") if raw else []
            indipara.append({"indicator": indicator, "indiparams": indiparams})

        result = self._request(
            "basic_data_service", {"codes": symbols, "indipara": indipara}
        )
        errorcode = result.get("errorcode")
        if errorcode != 0:
            logger.error(
                f"iFinD HTTP basic data failed for {symbols} ({indicators}) "
                f"(errorcode={errorcode}): {result.get('errmsg')}"
            )
            return SimpleNamespace(
                errorcode=errorcode if errorcode is not None else -1,
                errmsg=result.get("errmsg", ""),
                data=pd.DataFrame(),
            )
        return SimpleNamespace(
            errorcode=0,
            errmsg=result.get("errmsg", ""),
            data=self._tables_to_frame(result),
        )

    def _query_history_quotes(
        self,
        symbol: str,
        indicators: str,
        params: str,
        start_date: str,
        end_date: str,
    ):
        """``THS_HQ`` over HTTP: ``POST /cmd_history_quotation``."""
        payload = {
            "codes": symbol,
            "indicators": indicators,
            "startdate": start_date,
            "enddate": end_date,
        }
        functionpara = self._parse_history_params(params)
        if functionpara:
            payload["functionpara"] = functionpara

        result = self._request("cmd_history_quotation", payload)
        errorcode = result.get("errorcode")
        if errorcode != 0:
            logger.error(
                f"iFinD HTTP history quotes failed for {symbol} "
                f"(errorcode={errorcode}): {result.get('errmsg')}"
            )
            return SimpleNamespace(
                errorcode=errorcode if errorcode is not None else -1,
                errmsg=result.get("errmsg", ""),
                data=pd.DataFrame(),
            )
        return SimpleNamespace(
            errorcode=0,
            errmsg=result.get("errmsg", ""),
            data=self._history_tables_to_frame(result),
        )

    def fetch_historical_daily(
        self,
        code: str,
        start_date: date,
        end_date: date,
    ) -> pd.DataFrame:
        """Fetch daily bars over HTTP, mirroring THSDataSource.fetch_historical_daily."""
        result = self._request(
            "cmd_history_quotation",
            {
                "codes": code,
                "indicators": ",".join(
                    "amount" if field == "amt" else field
                    for field in DAILY_BAR_FIELDS
                ),
                "startdate": start_date.strftime("%Y-%m-%d"),
                "enddate": end_date.strftime("%Y-%m-%d"),
            },
        )
        if result.get("errorcode") != 0:
            return pd.DataFrame()

        tables = result.get("tables") or []
        if not tables:
            return pd.DataFrame()

        table = tables[0]
        if not table.get("table") or not table.get("time"):
            return pd.DataFrame()

        df = pd.DataFrame(table["table"])
        df["date"] = table["time"]
        return normalize_daily_bars(df, start_date, end_date)


def normalize_daily_bars(
    df: pd.DataFrame,
    start_date: date,
    end_date: date,
) -> pd.DataFrame:
    """Normalize an iFinD daily-bar response to the seed CSV column layout."""
    df = df.rename(columns={"time": "date", "amount": "amt"}).copy()
    df["date"] = pd.to_datetime(df["date"]).dt.date
    for col in DAILY_BAR_FIELDS:
        if col not in df.columns:
            logger.error(f"iFinD daily bars missing field: {col}")
            return pd.DataFrame()
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=DAILY_BAR_FIELDS)
    df["amt"] = df["amt"] / 1e8
    df = df[(df["date"] >= start_date) & (df["date"] <= end_date)]
    df = df.sort_values("date").drop_duplicates("date", keep="last")
    return df.reset_index(drop=True)[["date", *DAILY_BAR_FIELDS]]


# Global instances. The HTTP source is always constructed (the gold data
# loader uses it as an explicit fallback); ``ths_source`` points at the local
# SDK when it is installed and at the HTTP API otherwise, so every service
# that imports ``ths_source`` keeps working on platforms without iFinDPy.
akshare_source = AKShareDataSource()
ifind_http_source = IFindHTTPDataSource()
ths_source = THSDataSource() if IFIND_SDK_AVAILABLE else ifind_http_source
