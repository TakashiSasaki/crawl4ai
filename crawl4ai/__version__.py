"""Fork identity for a checkout or source archive. Wheels freeze it at build time."""
import os
from pathlib import Path
import re
import subprocess

UPSTREAM_VERSION = "0.9.6"
GIT_ARCHIVE_REVISION = "$Format:%H$"
__nightly_version__ = None


def _source_version() -> str:
    root = Path(__file__).resolve().parent.parent
    revision = os.environ.get("CRAWL4AI_BUILD_REVISION")
    if revision is not None and not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("CRAWL4AI_BUILD_REVISION must be a full lowercase Git SHA")
    archive = GIT_ARCHIVE_REVISION
    if re.fullmatch("[0-9a-f]{40}", archive):
        if revision is not None and revision != archive:
            raise ValueError("CRAWL4AI_BUILD_REVISION does not match the Git archive")
        revision = archive
    dirty = False
    dotgit = root / ".git"
    checkout = dotgit.exists()
    if dotgit.is_file() and revision is not None:
        # A copied linked worktree has an external gitdir. Its operator may
        # pass a full build revision when that directory is outside the image.
        link = dotgit.read_text().strip()
        if link.startswith("gitdir: ") and not (root / link[8:]).is_dir():
            checkout = False
    if checkout:
        def git(*args):
            return subprocess.check_output(
                ["git", "--no-optional-locks", *args], cwd=root, text=True, stderr=subprocess.DEVNULL,
            ).strip()

        if Path(git("rev-parse", "--show-toplevel")).resolve() != root:
            raise ValueError("Unexpected Git checkout for Crawl4AI")
        head = git("rev-parse", "--verify", "HEAD")
        if revision is not None and revision != head:
            raise ValueError("CRAWL4AI_BUILD_REVISION does not match HEAD")
        revision = head
        dirty = bool(git("status", "--porcelain", "--untracked-files=normal"))
    if revision is None:
        # Preserve provenance across the standard sdist -> wheel build.
        metadata = root / "PKG-INFO"
        if metadata.is_file():
            from email.parser import BytesHeaderParser

            with metadata.open("rb") as stream:
                version = BytesHeaderParser().parse(stream).get("Version", "")
            if re.fullmatch(re.escape(UPSTREAM_VERSION) + r"\+local\.[a-f0-9]{12}(\.dirty)?", version):
                return version
        return f"{UPSTREAM_VERSION}+local.unversioned"
    return f"{UPSTREAM_VERSION}+local.{revision[:12]}" + (".dirty" if dirty else "")


__version__ = _source_version()
