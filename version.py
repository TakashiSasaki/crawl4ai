"""Identify the backend compatibility version and the adapter source revision."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent
UPSTREAM_VERSION = (ROOT / "upstream-version.txt").read_text().strip()


def version() -> str:
    try:
        revision = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--short=12", "HEAD"],
            stderr=subprocess.DEVNULL, text=True,
        ).strip()
        dirty = subprocess.check_output(
            ["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=normal"],
            stderr=subprocess.DEVNULL, text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return f"{UPSTREAM_VERSION}+local.unversioned"
    return f"{UPSTREAM_VERSION}+local.{revision}" + (".dirty" if dirty else "")
