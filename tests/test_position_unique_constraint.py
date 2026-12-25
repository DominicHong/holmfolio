"""Tests for Position unique constraint"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from backend.db.models import Asset, Portfolio, Position


def _make_position(
    portfolio_id: int,
    asset_id: int,
    position_date: date,
    quantity: str,
    average_cost: str,
    current_price: str,
    market_value: str,
    total_pnl: str,
) -> Position:
    """Build a Position from string decimals for concise test setup."""
    return Position(
        portfolio_id=portfolio_id,
        asset_id=asset_id,
        position_date=position_date,
        quantity=Decimal(quantity),
        average_cost=Decimal(average_cost),
        current_price=Decimal(current_price),
        market_value=Decimal(market_value),
        total_pnl=Decimal(total_pnl),
    )


@pytest.fixture
def position_test_data(test_db: Session):
    """Get pre-initialized test data for position tests."""
    return test_db._test_cny, test_db._test_portfolio, test_db._test_assets["600036.SH"]


def test_position_unique_constraint(test_db: Session, position_test_data):
    """Test that Position unique constraint prevents duplicate entries."""
    _, portfolio, asset = position_test_data

    position_date = date(2023, 1, 1)
    position1 = _make_position(
        portfolio.id, asset.id, position_date, "100", "150.00", "160.00", "16000.00", "1000.00"
    )
    test_db.add(position1)
    test_db.commit()

    # Same portfolio_id, asset_id, and position_date should violate the constraint.
    position2 = _make_position(
        portfolio.id, asset.id, position_date, "200", "155.00", "165.00", "33000.00", "2000.00"
    )
    test_db.add(position2)
    with pytest.raises(IntegrityError):
        test_db.commit()
    test_db.rollback()

    positions = test_db.exec(select(Position)).all()
    assert len(positions) == 1
    assert positions[0].quantity == Decimal("100")


def test_position_different_dates_allowed(test_db: Session, position_test_data):
    """Test that positions with different dates are allowed."""
    _, portfolio, asset = position_test_data

    position1 = _make_position(
        portfolio.id, asset.id, date(2023, 1, 1),
        "100", "150.00", "160.00", "16000.00", "1000.00",
    )
    test_db.add(position1)
    test_db.commit()

    position2 = _make_position(
        portfolio.id, asset.id, date(2023, 1, 2),
        "200", "155.00", "165.00", "33000.00", "2000.00",
    )
    test_db.add(position2)
    test_db.commit()

    assert len(test_db.exec(select(Position)).all()) == 2


def test_position_different_assets_allowed(test_db: Session, position_test_data):
    """Test that positions with different assets on the same date are allowed."""
    currency, portfolio, asset = position_test_data

    position_date = date(2023, 1, 1)
    position1 = _make_position(
        portfolio.id, asset.id, position_date,
        "100", "150.00", "160.00", "16000.00", "1000.00",
    )
    test_db.add(position1)
    test_db.commit()

    asset2 = Asset(symbol="GOOGL", name="Alphabet Inc.", type="stock", currency_id=currency.id)
    test_db.add(asset2)
    test_db.commit()
    test_db.refresh(asset2)

    position2 = _make_position(
        portfolio.id, asset2.id, position_date,
        "50", "2500.00", "2600.00", "130000.00", "5000.00",
    )
    test_db.add(position2)
    test_db.commit()

    assert len(test_db.exec(select(Position)).all()) == 2


def test_position_different_portfolios_allowed(test_db: Session, position_test_data):
    """Test that positions with different portfolios on the same date are allowed."""
    currency, portfolio, asset = position_test_data

    position_date = date(2023, 1, 1)
    position1 = _make_position(
        portfolio.id, asset.id, position_date,
        "100", "150.00", "160.00", "16000.00", "1000.00",
    )
    test_db.add(position1)
    test_db.commit()

    portfolio2 = Portfolio(name="Test Portfolio 2", base_currency_id=currency.id)
    test_db.add(portfolio2)
    test_db.commit()
    test_db.refresh(portfolio2)

    position2 = _make_position(
        portfolio2.id, asset.id, position_date,
        "200", "155.00", "165.00", "33000.00", "2000.00",
    )
    test_db.add(position2)
    test_db.commit()

    assert len(test_db.exec(select(Position)).all()) == 2
