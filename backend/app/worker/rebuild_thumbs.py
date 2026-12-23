"""Regenerate every thumbnail from its original: `python -m app.worker.rebuild_thumbs`.

A one-off for thumbnails made before EXIF orientation was applied. Safe to
re-run: each thumbnail is replaced only once its successor is fully written,
and nothing in the database changes.
"""

import asyncio
import logging
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import SessionLocal, engine
from app.models import Image
from app.services import storage

log = logging.getLogger(__name__)

BATCH_SIZE = 100


async def rebuild(
    sessions: async_sessionmaker[AsyncSession], batch_size: int = BATCH_SIZE
) -> tuple[int, int]:
    """Returns how many thumbnails were rebuilt and how many were skipped."""
    rebuilt = skipped = last_id = 0
    while True:
        # A session per batch, so no transaction stays open while files are resized.
        async with sessions() as db:
            rows = (
                await db.execute(
                    sa.select(Image.id, Image.original_path, Image.thumb_path)
                    .where(Image.thumb_path.is_not(None), Image.id > last_id)
                    .order_by(Image.id)
                    .limit(batch_size)
                )
            ).all()
        if not rows:
            return rebuilt, skipped
        for image_id, original_path, thumb_path in rows:
            try:
                await asyncio.to_thread(
                    storage.make_thumbnail, Path(original_path), Path(thumb_path)
                )
                rebuilt += 1
            except Exception as exc:
                log.warning("skipped image %s (%s): %s", image_id, original_path, exc)
                skipped += 1
        last_id = rows[-1].id


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        rebuilt, skipped = await rebuild(SessionLocal)
    finally:
        await engine.dispose()
    print(f"thumbnails rebuilt: {rebuilt}, skipped: {skipped}")


if __name__ == "__main__":
    asyncio.run(main())
