"""Tests for all-in P&L cash flows (tax/interest) and diluted average cost."""

from datetime import date
from decimal import Decimal

import pytest
from sqlmodel import Session

from backend.db.models import Price, Transaction
from backend.services.position import PositionService


def _make_txn(
    portfolio_id: int,
    asset_id: int,
    currency_id: int,
    trade_date: date,
    action: str,
    amount: str,
    fees: str = "0",
    quantity: str = "0",
    price: str = "0",
) -> Transaction:
    """Build a transaction with Decimal fields from string values."""
    return Transaction(
        portfolio_id=portfolio_id,
        trade_date=trade_date,
        action=action,
        asset_id=asset_id,
        quantity=Decimal(quantity),
        price=Decimal(price),
        amount=Decimal(amount),
        fees=Decimal(fees),
        currency_id=currency_id,
    )


@pytest.fixture
def pnl_test_data(test_db: Session):
    """Seed buy, sell, dividend, tax and interest transactions for one stock.

    Stock: 100 shares bought @ 100 (fees 10), 50 sold @ 110 (fees 5),
    dividend 300 (fees 3), tax 20, interest 15 (fees 1).
    Latest price on 2025-03-01 is 105 -> remaining 50 shares worth 5,250.
    """
    cny = test_db._test_cny
    portfolio = test_db._test_portfolio
    stock = test_db._test_assets["600036.SH"]
    cash = test_db._test_assets["CNY_CASH"]

    txns = [
        _make_txn(
            portfolio.id, cash.id, cny.id, date(2025, 1, 1),
            "cash_in", "100000", quantity="100000", price="1",
        ),
        _make_txn(
            portfolio.id, stock.id, cny.id, date(2025, 1, 2),
            "buy", "10000", fees="10", quantity="100", price="100",
        ),
        _make_txn(
            portfolio.id, stock.id, cny.id, date(2025, 2, 10),
            "sell", "5500", fees="5", quantity="50", price="110",
        ),
        _make_txn(
            portfolio.id, stock.id, cny.id, date(2025, 2, 15),
            "dividends", "300", fees="3", quantity="300", price="1",
        ),
        _make_txn(
            portfolio.id, stock.id, cny.id, date(2025, 2, 20),
            "tax", "20",
        ),
        _make_txn(
            portfolio.id, stock.id, cny.id, date(2025, 2, 25),
            "interest", "15", fees="1",
        ),
    ]
    test_db.add_all(txns)
    test_db.add(
        Price(
            asset_id=stock.id,
            price_date=date(2025, 3, 1),
            price=Decimal("105"),
            price_type="manual",
        )
    )
    test_db.commit()
    return portfolio, stock, cash, cny


def test_total_pnl_includes_tax_and_interest(test_db: Session, pnl_test_data):
    """total_pnl = market value + sale + dividends + interest - buys - tax."""
    portfolio, stock, cash, _ = pnl_test_data
    service = PositionService(test_db)

    positions = service.compute_period_end_positions(
        portfolio_id=portfolio.id,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 3, 1),
        save_to_db=False,
    )

    stock_pos = positions[stock.id]
    assert float(stock_pos.quantity) == 50.0
    assert float(stock_pos.market_value) == 5250.0
    # 5250 + 5495 (sale) + 297 (dividend) + 14 (interest) - 10010 (buy) - 20 (tax)
    assert stock_pos.total_pnl == Decimal("1026")

    # Cash balance reflects every inflow/outflow, including tax and interest
    cash_pos = positions[cash.id]
    assert float(cash_pos.quantity) == 95776.0


def test_net_invested_by_asset_includes_all_pnl_items(test_db: Session, pnl_test_data):
    """Net invested = buys + tax - sells - dividends - interest, net of fees."""
    portfolio, stock, cash, _ = pnl_test_data
    service = PositionService(test_db)

    net_by_asset = service.get_net_invested_by_asset(portfolio.id, date(2025, 3, 1))
    # 10010 (buy) + 20 (tax) - 5495 (sale) - 297 (dividend) - 14 (interest)
    assert net_by_asset[stock.id] == Decimal("4224")
    # cash_in / cash_out are capital flows and do not affect net invested
    assert net_by_asset.get(cash.id, Decimal("0")) == Decimal("0")

    # End date cutoff excludes the tax (02-20) and interest (02-25)
    earlier = service.get_net_invested_by_asset(portfolio.id, date(2025, 2, 18))
    assert earlier[stock.id] == Decimal("4218")


def test_positions_endpoint_returns_diluted_average_cost(test_db: Session, pnl_test_data):
    """The positions API exposes diluted cost = net invested / quantity."""
    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.db import get_session

    portfolio, stock, cash, _ = pnl_test_data
    service = PositionService(test_db)
    service.compute_period_end_positions(
        portfolio_id=portfolio.id,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 3, 1),
        save_to_db=True,
    )

    def override_get_session():
        yield test_db

    app.dependency_overrides[get_session] = override_get_session
    try:
        client = TestClient(app)
        resp = client.get(f"/api/v1/portfolios/{portfolio.id}/positions")
        assert resp.status_code == 200
        by_symbol = {p["symbol"]: p for p in resp.json()}

        stock_pos = by_symbol[stock.symbol]
        assert stock_pos["average_cost"] == pytest.approx(100.1)
        # 4224 net invested / 50 shares = 84.48; equals (market value - total pnl) / quantity
        assert stock_pos["diluted_average_cost"] == pytest.approx(84.48)
        assert (
            stock_pos["market_value"] - stock_pos["total_pnl"]
        ) / stock_pos["quantity"] == pytest.approx(84.48)

        # Cash assets do not report a diluted cost
        assert by_symbol[cash.symbol]["diluted_average_cost"] is None
    finally:
        app.dependency_overrides.pop(get_session, None)
