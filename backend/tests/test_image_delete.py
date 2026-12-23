"""Deleting a photo: its files go only after the row is gone, and a photo
whose expense bounds a trip cannot be deleted out from under the trip."""

from pathlib import Path

import pytest
import sqlalchemy as sa

from app.models import Expense, Image
from app.services.analysis import run_image_analysis
from tests.conftest import register
from tests.util import make_jpeg


async def _upload(client, name, color):
    response = await client.post(
        "/api/images", files=[("files", (name, make_jpeg(color=color), "image/jpeg"))]
    )
    assert response.status_code == 201, response.text
    return response.json()[0]


async def _analyze(db_sessionmaker, image_id):
    async with db_sessionmaker() as db:
        await run_image_analysis(db, image_id)
    async with db_sessionmaker() as db:
        image = await db.get(Image, image_id)
        return image.original_path, image.thumb_path


async def _expense_for(client, image_id, total, when, description):
    response = await client.post(
        "/api/expenses",
        json={
            "total": total,
            "currency": "THB",
            "description": description,
            "spent_at": when,
            "image_id": image_id,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _trip(client, start, end, title="Chiang Mai weekend"):
    response = await client.post(
        "/api/trips",
        json={"title": title, "start_expense_id": start["id"], "end_expense_id": end["id"]},
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.parametrize("bound", ["start", "end"])
async def test_deleting_a_photo_whose_expense_bounds_a_trip_is_refused(
    client, db_sessionmaker, bound
):
    await register(client)
    start_image = await _upload(client, "start.jpg", (1, 1, 1))
    end_image = await _upload(client, "end.jpg", (2, 2, 2))
    start_paths = await _analyze(db_sessionmaker, start_image["id"])
    end_paths = await _analyze(db_sessionmaker, end_image["id"])
    start_expense = await _expense_for(
        client, start_image["id"], "600", "2026-08-01T09:00:00Z", "Flight out"
    )
    end_expense = await _expense_for(
        client, end_image["id"], "890", "2026-08-02T11:25:00Z", "Souvenir"
    )
    await _trip(client, start_expense, end_expense)

    target = start_image if bound == "start" else end_image
    paths = start_paths if bound == "start" else end_paths
    response = await client.delete(f"/api/images/{target['id']}")
    assert response.status_code == 409, response.text
    assert "Chiang Mai weekend" in response.json()["detail"]
    assert "start or end" in response.json()["detail"]

    # Row, expense, original and thumbnail all still exist
    async with db_sessionmaker() as db:
        assert await db.get(Image, target["id"]) is not None
        expense_id = start_expense["id"] if bound == "start" else end_expense["id"]
        assert await db.get(Expense, expense_id) is not None
    assert Path(paths[0]).is_file()
    assert paths[1] is not None and Path(paths[1]).is_file()


async def test_deleting_an_ordinary_photo_removes_the_row_and_both_files(client, db_sessionmaker):
    await register(client)
    created = await _upload(client, "ordinary.jpg", (3, 3, 3))
    original_path, thumb_path = await _analyze(db_sessionmaker, created["id"])
    assert Path(original_path).is_file()
    assert thumb_path is not None and Path(thumb_path).is_file()

    response = await client.delete(f"/api/images/{created['id']}")
    assert response.status_code == 204, response.text
    assert (await client.get(f"/api/images/{created['id']}")).status_code == 404
    async with db_sessionmaker() as db:
        assert await db.get(Image, created["id"]) is None
    assert not Path(original_path).exists()
    assert not Path(thumb_path).exists()


async def test_a_failed_unlink_after_the_commit_is_logged_not_an_error(
    client, db_sessionmaker, monkeypatch, caplog
):
    import logging

    await register(client)
    created = await _upload(client, "stuck.jpg", (4, 4, 4))
    original_path, thumb_path = await _analyze(db_sessionmaker, created["id"])

    def boom(self, **kwargs):
        raise OSError("disk stuck")

    monkeypatch.setattr(Path, "unlink", boom)
    with caplog.at_level(logging.WARNING, logger="app.routers.images"):
        response = await client.delete(f"/api/images/{created['id']}")
    assert response.status_code == 204, response.text
    assert "failed to unlink" in caplog.text
    # The commit already happened, so the row is gone even though the
    # files could not be removed.
    async with db_sessionmaker() as db:
        assert await db.get(Image, created["id"]) is None
    assert Path(original_path).is_file()
    assert Path(thumb_path).is_file()


async def test_deleting_an_unlinked_photo_still_works(client, db_sessionmaker):
    """An image with no expense bounds no trip, so it deletes freely."""
    await register(client)
    created = await _upload(client, "loose.jpg", (5, 5, 5))
    await _analyze(db_sessionmaker, created["id"])
    assert (await client.delete(f"/api/images/{created['id']}")).status_code == 204
    async with db_sessionmaker() as db:
        assert await db.scalar(sa.select(sa.func.count()).select_from(Image)) == 0
