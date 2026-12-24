"""A foreign expense moved to another day gets that day's rate.

Unless the user typed or accepted the rate: that is what they say they paid,
and it stays whichever day the money is filed under. Both ways of moving the
date are covered — editing the expense, and editing its receipt photo.
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

import app.services.analysis as analysis_mod
import app.services.fx as fx_mod
from app.services.analysis import run_image_analysis
from app.services.vision import ReceiptData, VisionResult
from tests.conftest import register
from tests.util import make_jpeg

# JPY -> THB on each day used here
RATES = {
    date(2026, 3, 2): Decimal("0.20"),
    date(2026, 3, 5): Decimal("0.25"),
}
FIRST = "2026-03-02T12:00:00Z"
SECOND = "2026-03-05T12:00:00Z"
ROUTES = ["expense", "photo"]
SETTLED = ["typed", "accepted"]


@pytest.fixture
def lookups(monkeypatch) -> list[date | None]:
    """Stub the FX API, recording each day a rate was asked for."""
    asked: list[date | None] = []

    async def _fetch(from_currency, to_currency, on=None):
        asked.append(on)
        if on not in RATES:
            return None
        return RATES[on], on

    monkeypatch.setattr(fx_mod, "_fetch_rate", _fetch)
    return asked


async def _add(client, currency="JPY") -> dict:
    response = await client.post(
        "/api/expenses", json={"total": "1000", "currency": currency, "spent_at": FIRST}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _a_receipt(client, db_sessionmaker, monkeypatch, currency="JPY"):
    """A receipt photo taken on the first day, and the expense read off it."""

    async def fake_vision(path, mime, context=None):
        return VisionResult(
            kind="receipt",
            caption="Receipt",
            labels=["receipt"],
            receipt=ReceiptData(merchant="Ramen Ya", currency=currency, total=1000),
        )

    monkeypatch.setattr(analysis_mod, "analyze_image_content", fake_vision)
    jpeg = make_jpeg(taken_at=datetime(2026, 3, 2, 12, 0, tzinfo=UTC))
    created = await client.post(
        "/api/images", files=[("files", ("r.jpg", jpeg, "image/jpeg"))]
    )
    image_id = created.json()[0]["id"]
    async with db_sessionmaker() as db:
        await run_image_analysis(db, image_id)
    return image_id, await _only_expense(client)


async def _only_expense(client) -> dict:
    return (await client.get("/api/expenses")).json()[0]


async def _setup(route, client, db_sessionmaker, monkeypatch, currency="JPY"):
    """An expense on the first day, and a way to move it by the given route."""
    await register(client)
    if route == "photo":
        image_id, expense = await _a_receipt(client, db_sessionmaker, monkeypatch, currency)
        url, field = f"/api/images/{image_id}", "taken_at"
    else:
        expense = await _add(client, currency)
        url, field = f"/api/expenses/{expense['id']}", "spent_at"

    async def move(when):
        response = await client.patch(url, json={field: when})
        assert response.status_code == 200, response.text
        return await _only_expense(client)

    return expense, move


async def _settle(client, expense, how) -> dict:
    body = {"fx_rate": "0.30"} if how == "typed" else {}
    response = await client.post(f"/api/expenses/{expense['id']}/confirm", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _rate_fields(expense) -> dict:
    keys = ("fx_rate", "fx_rate_source", "needs_review", "base_total_minor")
    return {key: expense[key] for key in keys}


@pytest.mark.parametrize("route", ROUTES)
async def test_an_unconfirmed_rate_follows_the_day(
    route, client, db_sessionmaker, monkeypatch, lookups
):
    expense, move = await _setup(route, client, db_sessionmaker, monkeypatch)
    assert expense["base_total_minor"] == 20000

    moved = await move(SECOND)

    assert _rate_fields(moved) == {
        "fx_rate": 0.25,
        "fx_rate_source": "api",
        "needs_review": True,
        "base_total_minor": 25000,
    }


async def test_reverting_the_photo_to_exif_brings_the_rate_back(
    client, db_sessionmaker, monkeypatch, lookups
):
    _, move = await _setup("photo", client, db_sessionmaker, monkeypatch)
    await move(SECOND)

    reverted = await move(None)

    assert reverted["spent_at"].startswith("2026-03-02")
    assert reverted["fx_rate"] == 0.2
    assert reverted["base_total_minor"] == 20000


@pytest.mark.parametrize("how", SETTLED)
@pytest.mark.parametrize("route", ROUTES)
async def test_a_settled_rate_stays_when_the_day_moves(
    route, how, client, db_sessionmaker, monkeypatch, lookups
):
    expense, move = await _setup(route, client, db_sessionmaker, monkeypatch)
    settled = await _settle(client, expense, how)
    assert settled["needs_review"] is False
    lookups.clear()

    moved = await move(SECOND)

    assert moved["spent_at"].startswith("2026-03-05")
    assert _rate_fields(moved) == _rate_fields(settled)
    assert lookups == []


@pytest.mark.parametrize("how", SETTLED)
async def test_resending_the_total_keeps_a_settled_rate(how, client, lookups):
    """The edit sheet sends `total` on every save, changed or not."""
    await register(client)
    settled = await _settle(client, await _add(client), how)

    updated = (
        await client.patch(
            f"/api/expenses/{settled['id']}", json={"spent_at": SECOND, "total": "1000"}
        )
    ).json()

    assert _rate_fields(updated) == _rate_fields(settled)


async def test_resending_the_total_still_reprices_an_unconfirmed_one(client, lookups):
    await register(client)
    expense = await _add(client)

    updated = (
        await client.patch(
            f"/api/expenses/{expense['id']}", json={"spent_at": SECOND, "total": "1000"}
        )
    ).json()

    assert updated["fx_rate"] == 0.25
    assert updated["base_total_minor"] == 25000
    assert updated["needs_review"] is True


@pytest.mark.parametrize("route", ROUTES)
async def test_a_new_time_on_the_same_day_looks_nothing_up(
    route, client, db_sessionmaker, monkeypatch, lookups
):
    expense, move = await _setup(route, client, db_sessionmaker, monkeypatch)
    lookups.clear()

    moved = await move("2026-03-02T23:30:00Z")

    assert moved["spent_at"].startswith("2026-03-02T23:30")
    assert _rate_fields(moved) == _rate_fields(expense)
    assert lookups == []


@pytest.mark.parametrize("route", ROUTES)
async def test_spend_in_the_base_currency_is_unaffected(
    route, client, db_sessionmaker, monkeypatch, lookups
):
    expense, move = await _setup(route, client, db_sessionmaker, monkeypatch, currency="THB")

    moved = await move(SECOND)

    assert _rate_fields(moved) == _rate_fields(expense)
    assert moved["fx_rate_source"] == "same"
    assert lookups == []


@pytest.fixture
def start_outage(lookups, monkeypatch):
    """Make every later lookup fail. Nothing "latest" was cached beforehand."""

    async def _fail(from_currency, to_currency, on=None):
        lookups.append(on)
        return None

    def start():
        lookups.clear()
        monkeypatch.setattr(fx_mod, "_fetch_rate", _fail)

    return start


@pytest.mark.parametrize("route", ROUTES)
async def test_a_failed_lookup_keeps_the_previous_rate(
    route, client, db_sessionmaker, monkeypatch, lookups, start_outage
):
    expense, move = await _setup(route, client, db_sessionmaker, monkeypatch)
    start_outage()

    moved = await move(SECOND)

    assert moved["spent_at"].startswith("2026-03-05")
    assert lookups, "the new day's rate should have been asked for"
    assert _rate_fields(moved) == _rate_fields(expense)
    assert _rate_fields(moved) == {
        "fx_rate": 0.2,
        "fx_rate_source": "api",
        "needs_review": True,
        "base_total_minor": 20000,
    }


async def test_a_failed_lookup_applies_the_previous_rate_to_a_new_total(client, start_outage):
    await register(client)
    expense = await _add(client)
    start_outage()

    response = await client.patch(
        f"/api/expenses/{expense['id']}", json={"spent_at": SECOND, "total": "3000"}
    )

    assert response.status_code == 200, response.text
    assert _rate_fields(response.json()) == {
        "fx_rate": 0.2,
        "fx_rate_source": "api",
        "needs_review": True,
        "base_total_minor": 60000,
    }


UNCONVERTED = {
    "fx_rate": None,
    "fx_rate_source": None,
    "needs_review": True,
    "base_total_minor": None,
}


@pytest.mark.parametrize("extra", [{}, {"spent_at": SECOND}, {"spent_at": SECOND, "total": "50"}])
async def test_a_failed_lookup_does_not_keep_the_rate_of_another_currency(
    extra, client, start_outage
):
    await register(client)
    expense = await _add(client)
    start_outage()

    response = await client.patch(
        f"/api/expenses/{expense['id']}", json={"currency": "USD", **extra}
    )

    assert response.status_code == 200, response.text
    assert _rate_fields(response.json()) == UNCONVERTED


async def test_a_failed_lookup_does_not_keep_the_rate_to_another_base(client, start_outage):
    await register(client)
    await _add(client)
    start_outage()

    response = await client.patch("/api/auth/me", json={"preferred_currency": "USD"})

    assert response.status_code == 200, response.text
    assert _rate_fields(await _only_expense(client)) == UNCONVERTED
