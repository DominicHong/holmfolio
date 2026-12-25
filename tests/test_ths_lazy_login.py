"""Tests for lazy THS login: login happens on first API use, not at import."""

from datetime import date
from types import SimpleNamespace

import pandas as pd

from backend import data_source


def _fresh_sdk_source(monkeypatch, calls: list[int]):
    """Build an isolated SDK-backed THSDataSource with mocked login/API."""
    monkeypatch.setattr(data_source, "IFIND_SDK_AVAILABLE", True)
    monkeypatch.setattr(
        data_source, "THS_iFinDLogin", lambda user, password: calls.append(1) or 0
    )
    monkeypatch.setitem(data_source._ENV, "IFIND_USER", "test-user")
    monkeypatch.setitem(data_source._ENV, "IFIND_PASSWORD", "test-password")
    monkeypatch.setattr(data_source.THSDataSource, "_instance", None)
    monkeypatch.setattr(data_source.THSDataSource, "_initialized", False)
    return data_source.THSDataSource()


def test_init_does_not_login(monkeypatch):
    calls: list[int] = []
    source = _fresh_sdk_source(monkeypatch, calls)

    assert calls == []
    assert source.login_status is None


def test_ensure_login_logs_in_only_when_needed(monkeypatch):
    calls: list[int] = []
    source = _fresh_sdk_source(monkeypatch, calls)

    monkeypatch.setattr(source, "login_status", 0)
    source._ensure_login()
    assert calls == []

    monkeypatch.setattr(source, "login_status", None)
    source._ensure_login()
    source._ensure_login()
    assert calls == [1]


def test_api_call_triggers_login(monkeypatch):
    calls: list[int] = []
    source = _fresh_sdk_source(monkeypatch, calls)
    monkeypatch.setattr(source, "login_status", None)
    monkeypatch.setattr(
        data_source,
        "THS_HQ",
        lambda *args, **kwargs: SimpleNamespace(
            errorcode=0, data=pd.DataFrame(), errmsg=""
        ),
    )

    df, source_name = source.fetch_historical_prices(
        "600036.SH", "stock", date(2026, 1, 1), date(2026, 1, 2)
    )

    assert calls == [1]
    assert df.empty
    assert source_name == ""
