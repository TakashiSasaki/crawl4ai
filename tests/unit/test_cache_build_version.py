from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from crawl4ai import utils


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
