import hashlib
import logging
from pathlib import Path
from uuid import uuid4

from PIL import Image as PILImage
from PIL import ImageOps
from pillow_heif import register_heif_opener

from app.config import settings

log = logging.getLogger(__name__)

register_heif_opener()

THUMB_MAX = 512

EXT_BY_MIME = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/heic": "heic",
    "image/heif": "heif",
    "image/gif": "gif",
    "image/tiff": "tiff",
    "image/avif": "avif",
    "image/bmp": "bmp",
}


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def media_dir(user_id: int, sha256: str) -> Path:
    # Shard by hash prefix so a directory never accumulates millions of entries
    return settings.media_root / str(user_id) / sha256[:2]


def save_original(user_id: int, sha256: str, ext: str, data: bytes) -> Path:
    directory = media_dir(user_id, sha256)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{sha256}.{ext}"
    if not path.exists():
        path.write_bytes(data)
    return path


def _upright(im: PILImage.Image) -> PILImage.Image:
    """Apply the EXIF orientation, which a re-saved JPEG would otherwise lose.

    pillow-heif already rotates HEIC on open and resets the tag, so this is a
    no-op there. Metadata too mangled to rewrite costs the rotation, not the
    thumbnail.
    """
    try:
        return ImageOps.exif_transpose(im)
    except Exception:
        log.warning("could not apply EXIF orientation", exc_info=True)
        return im


def make_thumbnail(original_path: Path, thumb_path: Path | None = None) -> Path:
    """Write the thumbnail of `original_path`, replacing any there only on success."""
    if thumb_path is None:
        thumb_path = original_path.with_name(f"{original_path.stem}_thumb.jpg")
    # Same directory as the target, so the final rename is atomic.
    tmp_path = thumb_path.with_name(f".{thumb_path.name}.{uuid4().hex}.tmp")
    try:
        with PILImage.open(original_path) as im:
            im = _upright(im).convert("RGB")
            im.thumbnail((THUMB_MAX, THUMB_MAX))
            im.save(tmp_path, "JPEG", quality=82)
        tmp_path.replace(thumb_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return thumb_path


def sniff_mime(data: bytes) -> str:
    """The raster type the bytes themselves are, or ``application/octet-stream``.

    The browser's content type is never consulted: an SVG (or anything else
    Pillow cannot open as a raster) labelled ``image/*`` is not an image here,
    and a real photo with an empty or wrong label is still recognised.
    """
    import io

    try:
        with PILImage.open(io.BytesIO(data)) as im:
            fmt = (im.format or "").lower()
    except Exception:
        return "application/octet-stream"
    return {
        "jpeg": "image/jpeg",
        # Phone JPEGs with multiple frames open as MPO, not JPEG.
        "mpo": "image/jpeg",
        "png": "image/png",
        "webp": "image/webp",
        "heif": "image/heic",
        "heic": "image/heic",
        "gif": "image/gif",
        "tiff": "image/tiff",
        "avif": "image/avif",
        "bmp": "image/bmp",
    }.get(fmt, "application/octet-stream")
