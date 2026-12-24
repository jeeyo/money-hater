"""Two first lookups of the same pair and day: the slower one uses the row it finds.

The edit sheet quotes a rate as soon as the date moves, so a save can easily be
looking up the same day while that quote is still being stored.
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import sqlalchemy as sa

import app.services.fx as fx_mod
from app.models import ExchangeRate
from tests.conftest import register

MARCH = date(2026, 3, 5)
FETCHED = Decimal("0.25")
RIVAL = Decimal("0.24")


@pytest.fixture
def race(db_sessionmaker, monkeypatch):
    """Have a rival store the same day's rate just before our own insert runs.

    That is after every cache check, wherever the code makes them. The rival's
    row is not committed: test sessions share one connection, so that would also
    commit whatever the caller has pending, and hide a fix that rolls it back.
    """
    engine = db_sessionmaker.kw["bind"].sync_engine
    listeners = []

    def start(day: date, *, is_latest: bool = False) -> list[date]:
        """Returns a list that holds the day once the rival has stored it."""
        stored: list[date] = []

        async def _fetch(from_currency, to_currency, on=None):
            return FETCHED, day

        def _rival_first(conn, cursor, statement, parameters, context, executemany):
            if stored or not statement.startswith("INSERT INTO exchange_rates"):
                return
            stored.append(day)  # first, as the insert below comes back through here
            conn.execute(
                sa.insert(ExchangeRate).values(
                    from_currency="JPY",
                    to_currency="THB",
                    rate=RIVAL,
                    as_of_date=day,
                    fetched_at=datetime.now(UTC),
                    is_latest=is_latest,
                )
            )

        monkeypatch.setattr(fx_mod, "_fetch_rate", _fetch)
        sa.event.listen(engine, "before_cursor_execute", _rival_first)
        listeners.append(_rival_first)
        return stored

    yield start
    for listener in listeners:
        sa.event.remove(engine, "before_cursor_execute", listener)


async def _only_row(db) -> ExchangeRate:
    query = sa.select(ExchangeRate).execution_options(populate_existing=True)
    return (await db.scalars(query)).one()


@pytest.mark.parametrize("is_latest", [False, True])
async def test_a_past_day_uses_the_rate_already_stored(db, race, is_latest):
    stored = race(MARCH, is_latest=is_latest)

    assert await fx_mod.get_rate(db, "JPY", "THB", on=MARCH) == RIVAL
    await db.commit()

    assert stored == [MARCH]
    row = await _only_row(db)
    assert Decimal(str(row.rate)) == RIVAL
    assert row.is_latest is is_latest


@pytest.mark.parametrize("is_latest", [False, True])
async def test_a_latest_lookup_refreshes_and_marks_the_stored_row(db, race, is_latest):
    today = datetime.now(UTC).date()
    stored = race(today, is_latest=is_latest)

    assert await fx_mod.get_rate(db, "JPY", "THB") == FETCHED
    await db.commit()

    assert stored == [today]
    row = await _only_row(db)
    assert Decimal(str(row.rate)) == FETCHED
    assert row.is_latest is True


async def test_an_edit_keeps_its_other_changes(client, race):
    await register(client)
    created = await client.post(
        "/api/expenses",
        json={"total": "1000", "currency": "JPY", "spent_at": "2026-03-02T12:00:00Z"},
    )
    assert created.status_code == 201, created.text
    stored = race(MARCH)

    response = await client.patch(
        f"/api/expenses/{created.json()['id']}",
        json={
            "spent_at": "2026-03-05T12:00:00Z",
            "total": "2000",
            "merchant": "Ramen Ya",
            "note": "with Aki",
        },
    )

    assert response.status_code == 200, response.text
    assert stored == [MARCH]
    (saved,) = (await client.get("/api/expenses")).json()
    assert saved["spent_at"].startswith("2026-03-05")
    assert saved["merchant"] == "Ramen Ya"
    assert saved["note"] == "with Aki"
    assert saved["fx_rate"] == float(RIVAL)
    assert saved["base_total_minor"] == 48000


async def test_a_new_expense_is_still_saved(client, race):
    await register(client)
    stored = race(MARCH)

    response = await client.post(
        "/api/expenses",
        json={"total": "1000", "currency": "JPY", "spent_at": "2026-03-05T12:00:00Z"},
    )

    assert response.status_code == 201, response.text
    assert stored == [MARCH]
    (saved,) = (await client.get("/api/expenses")).json()
    assert saved["fx_rate"] == float(RIVAL)
    assert saved["base_total_minor"] == 24000
