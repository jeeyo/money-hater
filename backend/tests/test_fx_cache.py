"""The rate cache: only a "latest" lookup may answer for today's rate."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
import sqlalchemy as sa

import app.services.fx as fx_mod
from app.models import ExchangeRate

MARCH = date(2024, 3, 15)
OLD_RATE = Decimal("39.1")
NEW_RATE = Decimal("41.7")


def _today() -> date:
    return datetime.now(UTC).date()


@pytest.fixture
def api(monkeypatch):
    """A stand-in for Frankfurter that records what it was asked for."""

    class Api:
        def __init__(self):
            self.calls: list[date | None] = []
            self.published = _today()
            self.down = False

        async def fetch(self, from_currency, to_currency, on=None):
            self.calls.append(on)
            if self.down:
                return None
            return (NEW_RATE, self.published) if on is None else (OLD_RATE, on)

    fake = Api()
    monkeypatch.setattr(fx_mod, "_fetch_rate", fake.fetch)
    return fake


async def _rows(db) -> list[ExchangeRate]:
    query = sa.select(ExchangeRate).order_by(ExchangeRate.as_of_date)
    return list((await db.scalars(query)).all())


async def test_a_historical_lookup_does_not_answer_for_today(db, api):
    assert await fx_mod.get_rate(db, "EUR", "THB", on=MARCH) == OLD_RATE
    await db.commit()
    assert await fx_mod.get_rate(db, "EUR", "THB") == NEW_RATE
    assert api.calls == [MARCH, None]
    assert [r.is_latest for r in await _rows(db)] == [False, True]


@pytest.mark.parametrize("days_old", [0, 3])
async def test_todays_rate_is_fetched_once(db, api, days_old):
    api.published = _today() - timedelta(days=days_old)
    assert await fx_mod.get_rate(db, "EUR", "THB") == NEW_RATE
    await db.commit()
    assert await fx_mod.get_rate(db, "EUR", "THB") == NEW_RATE
    assert api.calls == [None]


async def test_latest_fetch_marks_an_existing_historical_row(db, api):
    published = api.published = _today() - timedelta(days=2)
    await fx_mod.get_rate(db, "EUR", "THB", on=published)
    await db.commit()

    assert await fx_mod.get_rate(db, "EUR", "THB") == NEW_RATE
    await db.commit()

    (row,) = await _rows(db)
    assert row.is_latest is True
    assert Decimal(str(row.rate)) == NEW_RATE
    # A later lookup for that day reuses the row and leaves the mark alone
    assert await fx_mod.get_rate(db, "EUR", "THB", on=published) == NEW_RATE
    assert row.is_latest is True
    assert api.calls == [published, None]


async def test_outage_reuses_a_stale_latest_rate(db, api):
    db.add(
        ExchangeRate(
            from_currency="EUR",
            to_currency="THB",
            rate=NEW_RATE,
            as_of_date=_today() - timedelta(days=30),
            fetched_at=datetime.now(UTC) - timedelta(days=30),
            is_latest=True,
        )
    )
    await db.commit()
    api.down = True

    assert await fx_mod.get_rate(db, "EUR", "THB") == NEW_RATE
    assert api.calls == [None]


async def test_outage_with_only_historical_rates_gives_none(db, api):
    await fx_mod.get_rate(db, "EUR", "THB", on=MARCH)
    await db.commit()
    api.down = True

    assert await fx_mod.get_rate(db, "EUR", "THB") is None
