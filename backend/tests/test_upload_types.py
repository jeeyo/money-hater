"""Uploads are judged by their bytes, not the browser's content type.

An SVG labelled ``image/*`` is not a photo; a real photo labelled wrongly
(or not at all) still is. Served files never claim to be an SVG either.
"""

import io

import pytest
import sqlalchemy as sa
from PIL import Image as PILImage

from app.config import settings
from app.models import Image, User
from app.services import storage
from app.services.analysis import run_image_analysis
from tests.conftest import register
from tests.util import make_jpeg

SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg">'
    b"<script>alert(1)</script></svg>"
)


def _encode(fmt, **kwargs):
    buffer = io.BytesIO()
    PILImage.new("RGB", (8, 8), (10, 20, 30)).save(buffer, fmt, **kwargs)
    return buffer.getvalue()


def _mpo() -> bytes:
    buffer = io.BytesIO()
    first = PILImage.new("RGB", (8, 8), (255, 0, 0))
    second = PILImage.new("RGB", (8, 8), (0, 255, 0))
    first.save(buffer, "MPO", save_all=True, append_images=[second])
    return buffer.getvalue()


@pytest.mark.parametrize("content_type", ["image/svg+xml", "image/png"])
async def test_svg_with_a_script_is_refused_whatever_it_is_labelled(
    client, db_sessionmaker, content_type
):
    await register(client)
    response = await client.post(
        "/api/images", files=[("files", ("evil.svg", SVG, content_type))]
    )
    assert response.status_code == 415, response.text

    async with db_sessionmaker() as db:
        assert await db.scalar(sa.select(sa.func.count()).select_from(Image)) == 0
    originals = list(settings.media_root.rglob("*")) if settings.media_root.exists() else []
    assert [p for p in originals if p.is_file()] == []


def test_sniff_mime_decides_from_bytes_only():
    assert storage.sniff_mime(make_jpeg()) == "image/jpeg"
    assert storage.sniff_mime(_mpo()) == "image/jpeg"
    assert storage.sniff_mime(_encode("AVIF")) == "image/avif"
    assert storage.sniff_mime(_encode("BMP")) == "image/bmp"
    assert storage.sniff_mime(SVG) == "application/octet-stream"
    assert storage.sniff_mime(b"not an image") == "application/octet-stream"


async def test_mpo_photo_is_accepted_and_stored_as_jpeg(client, db_sessionmaker):
    await register(client)
    response = await client.post(
        "/api/images", files=[("files", ("phone.jpg", _mpo(), "image/jpeg"))]
    )
    assert response.status_code == 201, response.text
    assert response.json()[0]["mime"] == "image/jpeg"
    async with db_sessionmaker() as db:
        image = await db.get(Image, response.json()[0]["id"])
        assert image.original_path.endswith(".jpg")


async def test_jpeg_with_an_empty_content_type_is_still_accepted(client):
    await register(client)
    response = await client.post(
        "/api/images", files=[("files", ("IMG_0001.jpg", make_jpeg(color=(7, 7, 7)), ""))]
    )
    assert response.status_code == 201, response.text
    assert response.json()[0]["mime"] == "image/jpeg"


@pytest.mark.parametrize(
    ("fmt", "mime", "ext"), [("AVIF", "image/avif", ".avif"), ("BMP", "image/bmp", ".bmp")]
)
async def test_avif_and_bmp_are_recognised_from_the_bytes(client, db_sessionmaker, fmt, mime, ext):
    """Only the browser label used to admit these; a wrong label must not
    rewrite a real photo into a different type."""
    await register(client)
    response = await client.post(
        "/api/images", files=[("files", ("photo.bin", _encode(fmt), "image/png"))]
    )
    assert response.status_code == 201, response.text
    assert response.json()[0]["mime"] == mime
    async with db_sessionmaker() as db:
        image = await db.get(Image, response.json()[0]["id"])
        assert image.original_path.endswith(ext)


async def test_file_and_thumb_responses_send_nosniff(client, db_sessionmaker):
    await register(client)
    created = (
        await client.post(
            "/api/images", files=[("files", ("a.jpg", make_jpeg(color=(1, 2, 3)), "image/jpeg"))]
        )
    ).json()[0]
    async with db_sessionmaker() as db:
        await run_image_analysis(db, created["id"])

    for suffix in ("file", "thumb"):
        response = await client.get(f"/api/images/{created['id']}/{suffix}")
        assert response.status_code == 200, response.text
        assert response.headers["x-content-type-options"] == "nosniff"
    file_response = await client.get(f"/api/images/{created['id']}/file")
    assert file_response.headers["content-type"].startswith("image/jpeg")
    thumb_response = await client.get(f"/api/images/{created['id']}/thumb")
    assert thumb_response.headers["content-type"].startswith("image/jpeg")


async def test_preexisting_svg_row_is_not_served_as_svg(client, db_sessionmaker):
    await register(client)
    async with db_sessionmaker() as db:
        user = await db.scalar(sa.select(User))
        path = settings.media_root / "legacy" / "old.svg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(SVG)
        image = Image(
            user_id=user.id,
            sha256="b" * 64,
            original_path=str(path),
            mime="image/svg+xml",
            size_bytes=len(SVG),
        )
        db.add(image)
        await db.commit()
        image_id = image.id

    response = await client.get(f"/api/images/{image_id}/file")
    assert response.status_code == 200, response.text
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-type"].startswith("application/octet-stream")
    assert response.content == SVG
