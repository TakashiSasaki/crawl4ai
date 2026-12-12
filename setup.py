"""Build the SDK and optional facade without importing either or touching user data."""
from pathlib import Path
from runpy import run_path

from setuptools import setup
from setuptools.command.build_py import build_py

identity = run_path("crawl4ai/__version__.py")
if identity["__version__"].endswith(".unversioned"):
    raise ValueError("Set CRAWL4AI_BUILD_REVISION to the full commit SHA when building a Git archive")


class BuildPy(build_py):
    def run(self):
        super().run()
        if self.editable_mode:
            return
        # Freeze the same identity as METADATA in build output only. An installed
        # wheel must never consult a surrounding checkout or build environment.
        target = Path(self.build_lib) / "crawl4ai" / "__version__.py"
        target.write_text(
            f"UPSTREAM_VERSION = {identity['UPSTREAM_VERSION']!r}\n"
            f"__version__ = {self.distribution.get_version()!r}\n"
            "__nightly_version__ = None\n",
            encoding="utf-8",
        )


setup(version=identity["__version__"], cmdclass={"build_py": BuildPy})
