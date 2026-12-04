"""Currency service for currency conversion and management."""

from bisect import bisect_right
from datetime import date
from decimal import Decimal
from sqlmodel import select
from backend.db.models import Currency, ExchangeRate
from backend.services.base import BaseService


def _latest_on_or_before(
    series: tuple[list[date], list[Decimal]] | None, on_date: date
) -> Decimal | None:
    """Return the most recent rate in an ascending *series* on or before *on_date*."""
    if not series:
        return None
    dates, values = series
    index = bisect_right(dates, on_date) - 1
    return values[index] if index >= 0 else None


class CurrencyService(BaseService):
    """Service for currency conversion and management."""

    def get_primary_currency(self) -> Currency:
        """Get the primary currency."""
        primary = self.session.exec(
            select(Currency).where(Currency.is_primary == True)
        ).first()
        if not primary:
            # Create CNY as default primary currency
            primary = Currency(
                code="CNY", name="Chinese Yuan", symbol="¥", is_primary=True
            )
            self.session.add(primary)
            self.session.commit()
            self.session.refresh(primary)
        return primary

    def get_exchange_rate(self, currency_id: int, rate_date: date) -> Decimal:
        """Get exchange rate for converting currency to primary currency on a specific date."""
        primary_currency = self.get_primary_currency()
        if currency_id == primary_currency.id:
            return Decimal("1.0")

        # Get the most recent exchange rate before or on the date
        # Try direct rate: currency -> primary
        rate = self.session.exec(
            select(ExchangeRate)
            .where(ExchangeRate.from_currency_id == currency_id)
            .where(ExchangeRate.to_currency_id == primary_currency.id)
            .where(ExchangeRate.rate_date <= rate_date)
            .order_by(ExchangeRate.rate_date.desc())
        ).first()

        if rate:
            return rate.rate

        # Try inverse rate: primary -> currency, then calculate reciprocal
        inverse_rate = self.session.exec(
            select(ExchangeRate)
            .where(ExchangeRate.from_currency_id == primary_currency.id)
            .where(ExchangeRate.to_currency_id == currency_id)
            .where(ExchangeRate.rate_date <= rate_date)
            .order_by(ExchangeRate.rate_date.desc())
        ).first()

        if inverse_rate and inverse_rate.rate != 0:
            return Decimal("1.0") / inverse_rate.rate

        return Decimal("1.0")

    def get_exchange_rates_for_dates(
        self,
        currency_ids: list[int],
        dates: list[date],
    ) -> dict[date, dict[int, Decimal]]:
        """Resolve as-of exchange rates for many dates with two queries.

        latest direct rate on or before the date, inverse rate as fallback,
        but loads each currency's history once instead of querying once per date. 
        Currencies without any rate on or before a date are omitted for that date 
        so callers can decide how to handle the gap.

        Args:
            currency_ids: Currency ids to resolve (primary currency is skipped).
            dates: Dates that need rates.

        Returns:
            Mapping of date to {currency_id: rate}; empty when nothing to resolve.
        """
        if not currency_ids or not dates:
            return {}

        primary_currency = self.get_primary_currency()
        missing_ids = [cid for cid in currency_ids if cid != primary_currency.id]
        if not missing_ids:
            return {}

        latest_date = max(dates)

        direct_rates = self.session.exec(
            select(ExchangeRate)
            .where(ExchangeRate.from_currency_id.in_(missing_ids))
            .where(ExchangeRate.to_currency_id == primary_currency.id)
            .where(ExchangeRate.rate_date <= latest_date)
            .order_by(ExchangeRate.from_currency_id, ExchangeRate.rate_date)
        ).all()

        inverse_rates = self.session.exec(
            select(ExchangeRate)
            .where(ExchangeRate.from_currency_id == primary_currency.id)
            .where(ExchangeRate.to_currency_id.in_(missing_ids))
            .where(ExchangeRate.rate_date <= latest_date)
            .order_by(ExchangeRate.to_currency_id, ExchangeRate.rate_date)
        ).all()

        direct_series: dict[int, tuple[list[date], list[Decimal]]] = {}
        for rate in direct_rates:
            series = direct_series.setdefault(rate.from_currency_id, ([], []))
            series[0].append(rate.rate_date)
            series[1].append(rate.rate)

        inverse_series: dict[int, tuple[list[date], list[Decimal]]] = {}
        for rate in inverse_rates:
            series = inverse_series.setdefault(rate.to_currency_id, ([], []))
            series[0].append(rate.rate_date)
            series[1].append(rate.rate)

        result: dict[date, dict[int, Decimal]] = {}
        for rate_date in dates:
            rates_for_date: dict[int, Decimal] = {}
            for cid in missing_ids:
                value = _latest_on_or_before(direct_series.get(cid), rate_date)
                if value is None:
                    inverse_value = _latest_on_or_before(inverse_series.get(cid), rate_date)
                    if inverse_value is not None and inverse_value != 0:
                        value = Decimal("1.0") / inverse_value
                if value is not None:
                    rates_for_date[cid] = value
            result[rate_date] = rates_for_date

        return result

    def convert_to_primary_currency(
        self, amount: Decimal, currency_id: int, rate_date: date
    ) -> Decimal:
        """Convert amount to primary currency."""
        rate = self.get_exchange_rate(currency_id, rate_date)
        return amount * rate
