import io
from pathlib import Path

import piexif
import pytest
from PIL import Image as PILImage

from app.models import Image
from app.services import storage
from app.worker.rebuild_thumbs import rebuild

RED = (220, 30, 30)
BLUE = (30, 30, 220)


def _halves(orientation: int | None = None, fmt: str = "JPEG") -> bytes:
    """An 80x40 frame, red on the left and blue on the right."""
    im = PILImage.new("RGB", (80, 40), BLUE)
    im.paste(RED, (0, 0, 40, 40))
    zeroth = {} if orientation is None else {piexif.ImageIFD.Orientation: orientation}
    buffer = io.BytesIO()
    im.save(buffer, fmt, exif=piexif.dump({"0th": zeroth, "Exif": {}, "GPS": {}}))
    return buffer.getvalue()


def _write(directory: Path, name: str, data: bytes) -> Path:
    path = directory / name
    path.write_bytes(data)
    return path


def _assert_near(pixel, expected):
    assert all(abs(a - b) < 40 for a, b in zip(pixel, expected, strict=True)), pixel


def _assert_upright(thumb: Path):
    """Orientation 6 is a quarter turn clockwise: the left half ends up on top."""
    with PILImage.open(thumb) as im:
        assert im.size == (40, 80)
        _assert_near(im.getpixel((20, 10)), RED)
        _assert_near(im.getpixel((20, 70)), BLUE)
        # No tag left for a browser to rotate by a second time.
        assert im.getexif().get(piexif.ImageIFD.Orientation) is None


def test_orientation_6_yields_an_upright_thumbnail(tmp_path):
    original = _write(tmp_path, "a.jpg", _halves(6))
    _assert_upright(storage.make_thumbnail(original))


@pytest.mark.parametrize("orientation", [None, 1])
def test_unrotated_photos_are_left_as_they_are(tmp_path, orientation):
    original = _write(tmp_path, "a.jpg", _halves(orientation))
    with PILImage.open(storage.make_thumbnail(original)) as im:
        assert im.size == (80, 40)
        _assert_near(im.getpixel((10, 20)), RED)
        _assert_near(im.getpixel((70, 20)), BLUE)


def test_heic_is_not_rotated_twice(tmp_path):
    original = _write(tmp_path, "a.heic", _halves(6, "HEIF"))
    _assert_upright(storage.make_thumbnail(original))


def test_unusable_orientation_data_still_gets_a_thumbnail(tmp_path, monkeypatch):
    def _broken(im):
        raise ValueError("bad exif")

    monkeypatch.setattr(storage.ImageOps, "exif_transpose", _broken)
    original = _write(tmp_path, "a.jpg", _halves(6))
    with PILImage.open(storage.make_thumbnail(original)) as im:
        assert im.size == (80, 40)


def test_failed_write_keeps_the_existing_thumbnail(tmp_path, monkeypatch):
    original = _write(tmp_path, "a.jpg", _halves(6))
    thumb = _write(tmp_path, "a_thumb.jpg", b"old thumbnail")

    def _disk_full(self, fp, *args, **kwargs):
        Path(fp).write_bytes(b"half a jpeg")
        raise OSError("disk full")

    monkeypatch.setattr(PILImage.Image, "save", _disk_full)
    with pytest.raises(OSError):
        storage.make_thumbnail(original)

    assert thumb.read_bytes() == b"old thumbnail"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.jpg", "a_thumb.jpg"]


def _row(n: int, original: Path, thumb: Path | None) -> Image:
    return Image(
        user_id=1,
        sha256=str(n) * 64,
        original_path=str(original),
        thumb_path=str(thumb) if thumb else None,
        mime="image/jpeg",
        size_bytes=1,
    )


def _sideways(directory: Path, name: str) -> Path:
    """The thumbnail the old code made: the stored pixels, orientation ignored."""
    return _write(directory, name, _halves())


async def test_rebuild_fixes_sideways_thumbnails_and_can_be_rerun(db_sessionmaker, tmp_path):
    original = _write(tmp_path, "a.jpg", _halves(6))
    thumb = _sideways(tmp_path, "a_thumb.jpg")
    async with db_sessionmaker() as db:
        db.add(_row(1, original, thumb))
        await db.commit()

    assert await rebuild(db_sessionmaker) == (1, 0)
    _assert_upright(thumb)
    first = thumb.read_bytes()

    assert await rebuild(db_sessionmaker) == (1, 0)
    assert thumb.read_bytes() == first


async def test_rebuild_carries_on_past_bad_originals(db_sessionmaker, tmp_path):
    missing = tmp_path / "gone.jpg"
    corrupt = _write(tmp_path, "corrupt.jpg", b"not an image")
    truncated = _write(tmp_path, "cut.jpg", _halves(6)[:-200])
    good = _write(tmp_path, "good.jpg", _halves(6))
    kept = [_sideways(tmp_path, f"{p.stem}_thumb.jpg") for p in (missing, corrupt, truncated)]
    before = [p.read_bytes() for p in kept]
    good_thumb = _sideways(tmp_path, "good_thumb.jpg")

    async with db_sessionmaker() as db:
        db.add_all(
            [
                _row(1, missing, kept[0]),
                _row(2, corrupt, kept[1]),
                _row(3, truncated, kept[2]),
                # Never had a thumbnail: not this command's business.
                _row(4, good, None),
                _row(5, good, good_thumb),
            ]
        )
        await db.commit()

    # Smaller than the table, so paging is exercised.
    assert await rebuild(db_sessionmaker, batch_size=2) == (1, 3)
    assert [p.read_bytes() for p in kept] == before
    _assert_upright(good_thumb)
    assert not list(tmp_path.glob(".*.tmp"))
