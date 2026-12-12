"""Source versioning must also work without importing the SDK or MCP."""
from pathlib import Path
import os
from runpy import run_path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
VERSION = ROOT / "crawl4ai" / "__version__.py"


class ForkVersionTests(unittest.TestCase):
    def test_checkout_version(self):
        if not (ROOT / ".git").exists():
            self.skipTest("requires a checkout")
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)
        expected = f"0.9.6+local.{head[:12]}" + (".dirty" if dirty else "")
        self.assertEqual(run_path(str(VERSION))["__version__"], expected)

    def test_archive_uses_only_explicit_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "crawl4ai" / VERSION.name
            target.parent.mkdir()
            shutil.copyfile(VERSION, target)
            with patch.dict(os.environ, CRAWL4AI_BUILD_REVISION="abcdef1234" * 4), \
                    patch("subprocess.check_output", side_effect=AssertionError):
                self.assertEqual(run_path(str(target))["__version__"], "0.9.6+local.abcdef1234ab")
                for invalid in ("", "abcdef", "a" * 39 + "z", "a" * 40 + ".dirty"):
                    os.environ["CRAWL4AI_BUILD_REVISION"] = invalid
                    with self.assertRaises(ValueError):
                        run_path(str(target))

    def test_exported_archive_rejects_conflicting_revision(self):
        revision = "b" * 40
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "crawl4ai" / VERSION.name
            target.parent.mkdir()
            target.write_text(VERSION.read_text().replace("$Format:%H$", revision))
            with patch.dict(os.environ, clear=True):
                self.assertEqual(run_path(str(target))["__version__"], "0.9.6+local." + revision[:12])
                os.environ["CRAWL4AI_BUILD_REVISION"] = "c" * 40
                with self.assertRaisesRegex(ValueError, "does not match"):
                    run_path(str(target))

    def test_copied_worktree_with_explicit_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "crawl4ai" / VERSION.name
            target.parent.mkdir()
            shutil.copyfile(VERSION, target)
            (root / ".git").write_text("gitdir: missing-worktree-db\n")
            with patch.dict(os.environ, CRAWL4AI_BUILD_REVISION="d" * 40):
                self.assertEqual(run_path(str(target))["__version__"], "0.9.6+local." + "d" * 12)
