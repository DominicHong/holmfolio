"""Shared pure helpers for test data construction."""

from datetime import date, timedelta
from decimal import Decimal

from sqlmodel import Session

from backend.db.models import Position


def build_price_series(
    initial: Decimal,
    returns: list[Decimal],
    num_days: int,
) -> list[Decimal]:
    """Build a price series from decimal percentage returns (e.g. 10 = +10%)."""
    prices = [initial]
    for i in range(1, num_days):
        r = returns[(i - 1) % len(returns)]
        prices.append(prices[-1] * (Decimal("100") + r) / Decimal("100"))
    return prices


def add_position(
    session: Session,
    portfolio_id: int,
    asset_id: int,
    day: date,
    quantity: float | Decimal,
    price: float | Decimal,
) -> None:
    """Add a position with consistent market_value = quantity * price."""
    q = Decimal(str(quantity))
    p = Decimal(str(price))
    session.add(
        Position(
            portfolio_id=portfolio_id,
            asset_id=asset_id,
            position_date=day,
            quantity=q,
            average_cost=p,
            current_price=p,
            market_value=q * p,
            total_pnl=Decimal("0"),
        )
    )


def add_positions_from_series(
    session: Session,
    portfolio_id: int,
    asset_id: int,
    base_date: date,
    prices: list[Decimal],
    quantity: float | Decimal = 100,
) -> None:
    """Add one position per day following ``prices`` (length = num_days)."""
    for i, price in enumerate(prices):
        add_position(
            session,
            portfolio_id,
            asset_id,
            base_date + timedelta(days=i),
            quantity,
            price,
        )
