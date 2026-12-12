import os
import asyncio
import re
import tempfile
from pathlib import Path
import aiosqlite
from typing import Optional
import xxhash
from datetime import datetime
from .async_logger import AsyncLogger, LogLevel
from .utils import ensure_content_dirs, generate_content_hash

# Initialize logger
logger = AsyncLogger(log_level=LogLevel.DEBUG, verbose=True)


def verified_blob(directory: str, digest: str) -> Optional[bytes]:
    """Only recognize references to matching bytes in this field's store."""
    if not re.fullmatch("[0-9a-f]{16}", digest):
        return None
    path = Path(directory, digest)
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    return data if xxhash.xxh64(data).hexdigest() == digest else None


class DatabaseMigration:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.content_paths = ensure_content_dirs(os.path.dirname(db_path))

    async def _store_content(self, content: Optional[str], content_type: str) -> Optional[str]:
        if not content:
            return content
        return await asyncio.to_thread(self._externalize, content, content_type)

    def _externalize(self, content: str, content_type: str) -> str:
        directory = self.content_paths[content_type]
        if verified_blob(directory, content) is not None:
            return content

        digest = generate_content_hash(content)
        path = Path(directory, digest)
        data = content.encode("utf-8")
        try:
            with path.open("xb") as blob:
                blob.write(data)
        except FileExistsError:
            if verified_blob(directory, digest) != data:
                raise ValueError("Existing cache blob differs from migration content")
        return digest

    async def migrate_database(self):
        """Migrate existing database to file-based storage"""
        logger.info("Starting database migration...", tag="INIT")

        try:
            async with aiosqlite.connect(self.db_path) as db:
                # Get all rows
                async with db.execute(
                    """SELECT url, html, cleaned_html, markdown,
                       extracted_content, screenshot FROM crawled_data"""
                ) as cursor:
                    rows = await cursor.fetchall()

                migrated_count = 0
                for row in rows:
                    url, html, cleaned, markdown, extracted, screenshot = row
                    hashes = (
                        await self._store_content(html, "html"),
                        await self._store_content(cleaned, "cleaned"),
                        await self._store_content(markdown, "markdown"),
                        await self._store_content(extracted, "extracted"),
                        await self._store_content(screenshot, "screenshots"),
                    )
                    if hashes == row[1:]:
                        continue

                    await db.execute(
                        """
                        UPDATE crawled_data
                        SET html = ?,
                            cleaned_html = ?,
                            markdown = ?,
                            extracted_content = ?,
                            screenshot = ?
                        WHERE url = ?
                    """,
                        (*hashes, url),
                    )

                    migrated_count += 1
                    if migrated_count % 100 == 0:
                        logger.info(f"Migrated {migrated_count} records...", tag="INIT")

                await db.commit()
                logger.success(
                    f"Migration completed. {migrated_count} records processed.",
                    tag="COMPLETE",
                )

        except Exception as e:
            logger.error(
                message="Migration failed: {error}",
                tag="ERROR",
                params={"error": str(e)},
            )
            raise


async def backup_database(db_path: str) -> Optional[str]:
    """Take a consistent snapshot, including commits still in the WAL."""
    if not os.path.exists(db_path):
        logger.info("No existing database found. Skipping backup.", tag="INIT")
        return None

    source = Path(db_path).absolute()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fd, backup_path = tempfile.mkstemp(
        dir=source.parent, prefix=f"{source.name}.backup_{timestamp}_"
    )
    os.close(fd)
    try:
        async with aiosqlite.connect(source.as_uri() + "?mode=ro", uri=True) as db:
            async with aiosqlite.connect(backup_path) as target:
                await db.backup(target)
    except BaseException:
        os.unlink(backup_path)
        raise
    logger.info(f"Database backup created at: {backup_path}", tag="COMPLETE")
    return backup_path


async def run_migration(db_path: Optional[str] = None):
    """Run database migration"""
    if db_path is None:
        base = os.getenv("CRAWL4_AI_BASE_DIRECTORY", Path.home())
        db_path = os.path.join(base, ".crawl4ai", "crawl4ai.db")

    if not os.path.exists(db_path):
        logger.info("No existing database found. Skipping migration.", tag="INIT")
        return

    # Create backup first
    backup_path = await backup_database(db_path)
    if not backup_path:
        return

    migration = DatabaseMigration(db_path)
    await migration.migrate_database()


def main():
    """CLI entry point for migration"""
    import argparse

    parser = argparse.ArgumentParser(
        description="Migrate Crawl4AI database to file-based storage"
    )
    parser.add_argument("--db-path", help="Custom database path")
    args = parser.parse_args()

    asyncio.run(run_migration(args.db_path))


if __name__ == "__main__":
    main()
