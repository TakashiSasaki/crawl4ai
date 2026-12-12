"""Build twice in isolated archive copies, without network, SDK or MCP imports."""
from email.parser import BytesHeaderParser
import hashlib
from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]


class ForkWheelTests(unittest.TestCase):
    def test_archive_build(self):
        try:
            if int(version("setuptools").split(".")[0]) < 77:
                self.skipTest("requires the project's build-system dependencies")
            version("wheel")
        except PackageNotFoundError:
            self.skipTest("requires the project's build-system dependencies")
        archived = runpy.run_path(str(ROOT / "crawl4ai/__version__.py"))["GIT_ARCHIVE_REVISION"]
        revision = archived if len(archived) == 40 else "abcdef1234" * 4
        expected = "0.9.6+local." + revision[:12]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sentinel = root / ".crawl4ai/cache/untouched"
            sentinel.parent.mkdir(parents=True)
            sentinel.touch()
            env = dict(os.environ, CRAWL4AI_BUILD_REVISION=revision,
                       CRAWL4_AI_BASE_DIRECTORY=temp, SOURCE_DATE_EPOCH="1700000000")
            # Use one snapshot even when the checkout changes between builds.
            snapshot = root / "snapshot"
            shutil.copytree(ROOT / "crawl4ai", snapshot / "crawl4ai",
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            for filename in ("setup.py", "setup.cfg", "pyproject.toml", "MANIFEST.in",
                             "README.md", "LICENSE", "requirements.txt"):
                shutil.copyfile(ROOT / filename, snapshot / filename)
            wheels = []
            for name in ("first", "second"):
                source = shutil.copytree(snapshot, root / name)
                result = subprocess.run(
                    [sys.executable, "-c", "from setuptools.build_meta import build_wheel; build_wheel('dist')"],
                    cwd=source, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout)
                wheel, = (source / "dist").glob("*.whl")
                wheels.append(wheel)
            self.assertTrue(sentinel.exists())
            self.assertEqual(hashlib.sha256(wheels[0].read_bytes()).digest(),
                             hashlib.sha256(wheels[1].read_bytes()).digest())
            with zipfile.ZipFile(wheels[0]) as archive:
                metadata, = [path for path in archive.namelist() if path.endswith(".dist-info/METADATA")]
                info = BytesHeaderParser().parsebytes(archive.read(metadata))
                self.assertEqual(info["Version"], expected)
                self.assertEqual(set(info.get_all("Project-URL")), {
                    "Homepage, https://crawl4ai.com/",
                    "Source, https://github.com/unclecode/crawl4ai",
                    "Documentation, https://docs.crawl4ai.com",
                    "Get a free API key, https://crawl4ai.com/signin/?ref=pip",
                    "Fork, https://github.com/TakashiSasaki/crawl4ai",
                })
                self.assertIn("mcp", info.get_all("Provides-Extra"))
                self.assertTrue(any(dep.startswith("mcp") and 'extra == "mcp"' in dep
                                    for dep in info.get_all("Requires-Dist")))
                scripts = archive.read(metadata.replace("METADATA", "entry_points.txt")).decode()
                self.assertIn("crawl4ai-mcp = crawl4ai.agent_mcp.server:main", scripts)
                self.assertIn("crwl = crawl4ai.cli:main", scripts)
                for file in (snapshot / "crawl4ai/agent_mcp").rglob("*"):
                    if file.is_file() and file.suffix != ".pyc":
                        self.assertEqual(archive.read(file.relative_to(snapshot).as_posix()), file.read_bytes())
                module = archive.extract("crawl4ai/__version__.py", root / "installed")
                self.assertEqual(runpy.run_path(module)["__version__"], expected)
