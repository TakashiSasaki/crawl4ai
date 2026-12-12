#!/bin/bash
# Build the archived revision in its final release directory.
# Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
set -euo pipefail
umask 077
[[ ${ROOTFS_REVISION:?A staged Git revision is required} =~ ^[0-9a-f]{40}$ ]]
release=$(realpath ..)
test "$(findmnt -n -o TARGET -T "$release")" = /
export CRAWL4AI_BUILD_REVISION="$ROOTFS_REVISION"
# git archive gives each entry the commit timestamp.
export SOURCE_DATE_EPOCH
SOURCE_DATE_EPOCH=$(stat -c %Y pyproject.toml)
export PIP_DISABLE_PIP_VERSION_CHECK=1
export PYTHONDONTWRITEBYTECODE=1
/usr/bin/python3 -m venv .venv
python="$PWD/.venv/bin/python"
"$python" -m pip install -r deploy/native-mcp/requirements.lock setuptools==80.9.0 wheel==0.45.1
mkdir "$release/wheels"
"$python" -m pip wheel --no-build-isolation --no-deps --wheel-dir "$release/wheels" .
wheels=("$release"/wheels/*.whl)
test "${#wheels[@]}" = 1
"$python" -m pip install --force-reinstall --no-deps "${wheels[0]}"
"$python" -m pip check
(
    cd "$release/wheels"
    sha256sum *.whl > SHA256SUMS
    sha256sum --check SHA256SUMS
)
"$python" -I - "$ROOTFS_REVISION" <<'PY'
from importlib.metadata import distribution
from pathlib import Path
import sys

package = distribution("Crawl4AI")
expected = "+local." + sys.argv[1][:12]
if not package.version.endswith(expected):
    raise SystemExit(f"Wheel version {package.version} does not identify {sys.argv[1]}")
entry = next((e for e in package.entry_points if e.name == "crawl4ai-mcp"), None)
if entry is None or not (Path(sys.executable).parent / entry.name).is_file():
    raise SystemExit("The installed wheel has no native MCP entry point")
print(f"Installed {package.metadata['Name']} {package.version}")
PY
