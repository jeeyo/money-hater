"""Foreign exchange rates, cached daily in Postgres.

Rates come from Frankfurter (ECB reference rates, no API key). A rate is
always expressed as "units of `to_currency` per 1 unit of `from_currency`".
If the rate can't be fetched the expense simply carries no converted amount
and stays in the confirmation queue for the user to fill in by hand.

Past days' rates share the cache table with "latest" ones. Only rows marked
``is_latest`` may answer for today's rate.
"""

import logging
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import ExchangeRate

log = logging.getLogger(__name__)


async def _latest_cached(
    db: AsyncSession, from_currency: str, to_currency: str
) -> ExchangeRate | None:
    """The newest rate that a "latest" lookup returned, ignoring historical ones."""
    return await db.scalar(
        sa.select(ExchangeRate)
        .where(
            ExchangeRate.from_currency == from_currency,
            ExchangeRate.to_currency == to_currency,
            ExchangeRate.is_latest.is_(True),
        )
        .order_by(ExchangeRate.as_of_date.desc())
        .limit(1)
    )


async def _cached_for_date(
    db: AsyncSession, from_currency: str, to_currency: str, as_of: date
) -> ExchangeRate | None:
    return await db.scalar(
        sa.select(ExchangeRate).where(
            ExchangeRate.from_currency == from_currency,
            ExchangeRate.to_currency == to_currency,
            ExchangeRate.as_of_date == as_of,
        )
    )


async def _ensure_cached(
    db: AsyncSession, from_currency: str, to_currency: str, as_of: date, rate: Decimal
) -> ExchangeRate:
    """The cache row for a day, created with ``rate`` if there is none yet.

    Another request may have stored the same day while ours was being fetched.
    The insert then does nothing rather than fail, since a failure would take
    the caller's transaction, and the expense being saved in it, down too. A new
    row is not marked ``is_latest``; an existing one is returned as it is.
    """
    # Both databases take the same clause, but SQLAlchemy has it per dialect
    dialect = sqlite if db.get_bind().dialect.name == "sqlite" else postgresql
    await db.execute(
        dialect.insert(ExchangeRate)
        .values(
            from_currency=from_currency,
            to_currency=to_currency,
            rate=rate,
            as_of_date=as_of,
            fetched_at=datetime.now(UTC),
        )
        .on_conflict_do_nothing(index_elements=["from_currency", "to_currency", "as_of_date"])
    )
    row = await _cached_for_date(db, from_currency, to_currency, as_of)
    assert row is not None  # ours, or the one that made the insert do nothing
    return row


def _rate_url(on: date | None) -> str:
    """The latest-rate endpoint, or the same service's endpoint for one day.

    Frankfurter serves ``/latest`` and ``/YYYY-MM-DD`` side by side; for a
    weekend or holiday the dated one answers with the last rate published
    before it, which is the rate that applied that day.
    """
    url = settings.exchange_rate_api_url
    if on is None or not url.endswith("/latest"):
        return url
    return f"{url[: -len('latest')]}{on.isoformat()}"


async def _fetch_rate(
    from_currency: str, to_currency: str, on: date | None = None
) -> tuple[Decimal, date] | None:
    if not settings.exchange_rate_api_url:
        return None
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                _rate_url(on),
                params={"base": from_currency, "symbols": to_currency},
            )
            response.raise_for_status()
            payload = response.json()
        rate = payload["rates"][to_currency]
        as_of = datetime.strptime(payload["date"], "%Y-%m-%d").date()
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.warning("FX lookup %s->%s failed: %s", from_currency, to_currency, exc)
        return None
    return Decimal(str(rate)), as_of


async def _rate_on(
    db: AsyncSession, from_currency: str, to_currency: str, on: date
) -> Decimal | None:
    """The rate that applied on a past day.

    It never changes once published, so it is cached under the day asked for
    (not the day the ECB happened to publish it) and fetched at most once. A new
    row is left unmarked so it can never be taken for today's rate; an existing
    one is only read, so it keeps its mark.
    """
    cached = await _cached_for_date(db, from_currency, to_currency, on)
    if cached is not None:
        return Decimal(str(cached.rate))
    fetched = await _fetch_rate(from_currency, to_currency, on=on)
    if fetched is None:
        return None
    rate, _published = fetched
    row = await _ensure_cached(db, from_currency, to_currency, on, rate)
    return Decimal(str(row.rate))


async def get_rate(
    db: AsyncSession, from_currency: str, to_currency: str, on: date | None = None
) -> Decimal | None:
    """The rate for ``on`` (default today), from cache when possible.

    A past ``on`` gets that day's rate rather than today's, so a receipt from
    last month is not converted at whatever the market did since. If that day's
    rate cannot be had, today's stands in — the expense is flagged for review
    either way. Today's rate only ever comes from a "latest" lookup, so during an
    outage a stale one is reused but a historical one is not. Returns None if
    nothing is available.
    """
    from_currency, to_currency = from_currency.upper(), to_currency.upper()
    if from_currency == to_currency:
        return Decimal(1)

    now = datetime.now(UTC)
    today = now.date()
    if on is not None and on < today:
        historical = await _rate_on(db, from_currency, to_currency, on)
        if historical is not None:
            return historical
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    # ECB publishes on weekdays only, so the newest rate is often dated
    # earlier than today. Reuse it when we already looked today — that caps
    # the API at one call per pair per day instead of one per expense.
    latest = await _latest_cached(db, from_currency, to_currency)
    if latest is not None:
        fetched_at = latest.fetched_at
        if fetched_at is not None and fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=UTC)
        if latest.as_of_date == today or (fetched_at and fetched_at >= day_start):
            return Decimal(str(latest.rate))

    fetched = await _fetch_rate(from_currency, to_currency)
    if fetched is None:
        # Outage or no API configured: a stale rate beats no rate, and the
        # expense stays in the confirmation queue either way.
        return Decimal(str(latest.rate)) if latest is not None else None

    rate, as_of = fetched
    row = await _ensure_cached(db, from_currency, to_currency, as_of, rate)
    row.rate = rate
    row.fetched_at = now
    row.is_latest = True
    await db.flush()
    return rate
