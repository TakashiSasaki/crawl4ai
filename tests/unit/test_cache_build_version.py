import json
import runpy
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

import xxhash

from crawl4ai import async_database, migrations, utils


class CacheBuildVersionTests(TestCase):
    def test_local_build_of_same_release_reuses_existing_schema(self):
        with TemporaryDirectory() as root, patch.dict("os.environ", {"CRAWL4_AI_BASE_DIRECTORY": root}):
            manager = utils.VersionManager()
            Path(root, ".crawl4ai").mkdir()
            manager.version_file.write_text("0.9.6")
            with patch.object(utils.__version__, "__version__", "0.9.6+local.123456789abc"):
                self.assertFalse(manager.needs_update())
                manager.update_version()
                self.assertEqual(manager.version_file.read_text(), "0.9.6")
            with patch.object(utils.__version__, "__version__", "0.9.7+local.123456789abc"):
                self.assertTrue(manager.needs_update())


class CacheMigrationTests(IsolatedAsyncioTestCase):
    url = "https://example.invalid/page"
    html = "<html>\r\n<body>頁</body></html>"
    cleaned = "<p>頁</p>"
    markdown = json.dumps({"raw_markdown": "# 頁", "markdown_with_citations": "cited"})

    async def asyncSetUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory()))
        self.db = root / "configured" / "cache.db"
        self.db.parent.mkdir()
        stack.enter_context(patch.dict("os.environ", {
            "HOME": str(root), "CRAWL4_AI_BASE_DIRECTORY": str(root / "base")
        }))
        stack.enter_context(patch.multiple(
            async_database, DB_PATH=str(self.db), base_directory=str(self.db.parent)
        ))
        stack.enter_context(patch.object(migrations.logger, "verbose", False))
        self.manager = async_database.AsyncDatabaseManager(max_retries=1)
        self.manager.logger.log_file = None
        self.addAsyncCleanup(self.manager.cleanup)
        await self.manager.ainit_db()
        self.manager.version_manager.home_dir.mkdir(parents=True)
        self.manager.version_manager.update_version()

    def put(self, kind, content):
        data = content.encode()
        digest = xxhash.xxh64(data).hexdigest()
        Path(self.manager.content_paths[kind], digest).write_bytes(data)
        return digest

    def insert(self, html, cleaned, markdown, extracted="", screenshot=""):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""
                INSERT OR REPLACE INTO crawled_data
                (url, html, cleaned_html, markdown, extracted_content, screenshot, success, downloaded_files)
                VALUES (?, ?, ?, ?, ?, ?, 1, '[]')
            """, (self.url, html, cleaned, markdown, extracted, screenshot))

    def historical(self, html, cleaned, markdown):
        values = (html, cleaned, markdown)
        kinds = ("html", "cleaned", "markdown")
        embedded = [self.put(k, v) if v else "" for k, v in zip(kinds, values)]
        refs = [self.put(k, v) if v else "" for k, v in zip(kinds, embedded)]
        self.insert(*refs)
        return embedded, refs

    def snapshot(self):
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute("SELECT * FROM crawled_data").fetchall()
        files = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                 for folder in set(self.manager.content_paths.values())
                 for p in Path(folder).iterdir()}
        return rows, files

    def forbid_updates(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""CREATE TRIGGER no_update BEFORE UPDATE ON crawled_data
                          BEGIN SELECT RAISE(ABORT, 'unexpected rewrite'); END""")

    async def read(self):
        result = await self.manager.aget_cached_url(self.url)
        self.assertIsNotNone(result)
        return result.html, result.cleaned_html, result.markdown.raw_markdown

    async def test_configured_database_mixed_storage_and_repeat_migration(self):
        ref = self.put("html", self.html)
        literal = "0123456789abcdef"
        # A file of the same name with the wrong bytes is not proof of a reference.
        Path(self.manager.content_paths["markdown"], literal).write_text("unrelated")
        self.insert(ref, self.cleaned, literal, "[]", "image")
        self.manager.version_manager.version_file.unlink()
        self.assertEqual(await self.read(), (self.html, self.cleaned, literal))
        result = await self.manager.aget_cached_url(self.url)
        self.assertEqual((result.extracted_content, result.screenshot), ("[]", "image"))
        backup, = self.db.parent.glob("cache.db.backup_*")
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT markdown FROM crawled_data").fetchone(), (literal,))
        self.forbid_updates()
        before = self.snapshot()
        self.assertEqual(before[0][0][1], ref)
        await migrations.run_migration(str(self.db))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(list(self.db.parent.glob("cache.db.backup_*"))), 2)

    async def test_wal_backup_is_private_unique_and_standalone(self):
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("INSERT INTO crawled_data(url) VALUES ('committed')")
            writer.commit()
            self.assertGreater(Path(str(self.db) + "-wal").stat().st_size, 0)
            first = Path(await migrations.backup_database(str(self.db)))
            writer.execute("INSERT INTO crawled_data(url) VALUES ('later')")
            writer.commit()
            second = Path(await migrations.backup_database(str(self.db)))
            self.assertNotEqual(first, second)
            for path, count in ((first, 1), (second, 2)):
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM crawled_data").fetchone(), (count,))

    async def test_reconstructs_only_in_memory_and_survives_migration(self):
        self.historical(self.html, self.cleaned, self.markdown)
        self.forbid_updates()
        before = self.snapshot()
        self.assertEqual(await self.read(), (self.html, self.cleaned, "# 頁"))
        await migrations.run_migration(str(self.db))
        result = await self.manager.aget_cached_url(self.url)
        self.assertEqual(result.markdown.markdown_with_citations, "cited")
        self.assertEqual(self.snapshot(), before)

    async def test_legacy_plain_markdown_requires_three_verified_fields(self):
        for text in ("# Page\n", "\n"):
            self.historical(self.html, self.cleaned, text)
            self.assertEqual(await self.read(), (self.html, self.cleaned, text))
        self.historical(self.html, "", self.markdown)
        self.assertEqual(await self.read(), (self.html, "", "# 頁"))

    async def test_unrelated_or_ambiguous_chains_are_left_alone(self):
        for values in (
            ("plain", self.cleaned, self.markdown),
            (self.html, "plain", self.markdown),
            (self.html, self.cleaned, '{"other": "value"}\n'),
            (self.html, self.cleaned, '{"raw_markdown": null}'),
            (self.html, self.cleaned, '{"raw_markdown": "page", "fit_html": []}'),
            (self.html, self.cleaned, '{"raw_markdown": "unfinished"\n'),
            (self.html, self.cleaned, "0123456789abcdef"),
            (self.html, self.cleaned, "0123456789abcdef\n"),
            (self.html, self.cleaned, "unrelated"),
            (self.html, "", "# Page\n"),
            (self.html, self.html, "# Page\n"),
            (self.html, "<p>shared</p>\n", "<p>shared</p>\n"),
            ("<html>page</html>", self.cleaned, "# Page\n"),
            (self.cleaned, self.cleaned, "# Page\n"),
        ):
            with self.subTest(values=values):
                embedded, _ = self.historical(*values)
                self.assertEqual(await self.read(), tuple(embedded))

    async def test_both_hash_links_are_required(self):
        for index, kind in enumerate(("html", "cleaned", "markdown")):
            for outer in (True, False):
                with self.subTest(kind=kind, outer=outer):
                    embedded, refs = self.historical(self.html, self.cleaned, self.markdown)
                    if outer:
                        refs[index] = "0000000000000000"
                        Path(self.manager.content_paths[kind], refs[index]).write_text(embedded[index])
                        self.insert(*refs)
                    else:
                        Path(self.manager.content_paths[kind], embedded[index]).write_text(
                            '{"raw_markdown":"other"}' if kind == "markdown" else "<p>other</p>"
                        )
                    self.assertEqual(await self.read(), tuple(embedded))

    async def test_missing_target_does_not_cause_partial_recovery(self):
        embedded, _ = self.historical(self.html, self.cleaned, self.markdown)
        Path(self.manager.content_paths["cleaned"], embedded[1]).unlink()
        self.assertEqual(await self.read(), tuple(embedded))

    async def test_normal_hits_and_literal_hex_do_not_follow_other_blobs(self):
        literal = self.put("html", self.html)
        self.insert(self.put("html", literal), self.put("cleaned", self.cleaned),
                    self.put("markdown", self.markdown))
        with patch.object(migrations, "verified_blob", side_effect=AssertionError) as verify:
            self.assertEqual(await self.read(), (literal, self.cleaned, "# 頁"))
            verify.assert_not_called()

    async def test_offline_checker_covers_both_formats_and_excludes_fixture_origin(self):
        script = Path(__file__).resolve().parents[2] / "deploy/native-mcp/check_compat.py"
        checker = runpy.run_path(str(script))
        fixture = "http://127.0.0.1:8123/compat-test"
        self.insert(self.put("html", self.html), self.put("cleaned", self.cleaned),
                    self.put("markdown", "plain text"))
        self.url = fixture
        embedded, _ = self.historical(self.html, self.cleaned, self.markdown)
        with patch.object(async_database, "async_db_manager", self.manager):
            self.assertEqual(await checker["check_cache"](self.db, fixture), (1, 0))
            self.assertEqual(await checker["check_cache"](self.db, None), (1, 1))
            self.url = "https://example.invalid/old"
            self.historical(self.html, self.cleaned, self.markdown)
            self.assertEqual(await checker["check_cache"](self.db, fixture), (1, 1))
            Path(self.manager.content_paths["markdown"], embedded[2]).write_bytes(b"wrong")
            with patch.object(self.manager, "aget_cached_url") as read:
                with self.assertRaises(checker["CheckFailed"]):
                    await checker["check_cache"](self.db, fixture)
                read.assert_not_called()
