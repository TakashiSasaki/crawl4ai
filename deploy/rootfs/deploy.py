#!/usr/bin/python3
"""Stage or activate the paired Crawl4AI/SearXNG deployment on arm."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import urlopen

HOME = Path.home()
BASE = HOME / ".local/share/mcp-deploy"
RELEASES = BASE / "releases"
CADDY = HOME / "caddy/Caddyfile"
UNITS = HOME / ".config/systemd/user"
PROFILE = HOME / ".config/tunnel-client/searxng.yaml"
BRIDGE = HOME / "crawl4ai-service/sse_stdio_bridge.py"
APPS = ("crawl4ai", "searxng")
SOURCE = {app: Path(f"/data/{app}-mcp/main") for app in APPS}
UNIT_NAMES = tuple(f"{app}-mcp-http.service" for app in APPS)
SERVICE_CONFIGS = tuple(UNITS / name for name in UNIT_NAMES)
CONFIGS = (CADDY, PROFILE, BRIDGE, *SERVICE_CONFIGS)
CADDY_BIN = HOME / ".local/bin/caddy"
LIVE_CONTAINER = "searxng-mcp-local-searxng-1"


def run(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def output(*args):
    return run(*args, stdout=subprocess.PIPE, text=True).stdout.strip()


def get_json(url):
    with urlopen(url, timeout=5) as response:
        return json.load(response)


def until(check, seconds=45):
    deadline = time.monotonic() + seconds
    while True:
        try:
            return check()
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)


def compose(config, *args):
    return run("docker", "compose", "-p", "searxng-mcp-local", "-f", config, *args)


def save(path, data, mode=None):
    if mode is None:
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(data)
        name = Path(temp.name)
    try:
        name.chmod(mode)
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def configuration_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare_app(app, release):
    src, dst = SOURCE[app], release / app
    dst.mkdir()
    if output("git", "-C", src, "status", "--porcelain"):
        raise RuntimeError(f"Commit changes to {app} before staging")
    revision = output("git", "-C", src, "rev-parse", "HEAD")
    with tempfile.TemporaryFile() as archive:
        run("git", "-C", src, "archive", revision, stdout=archive)
        archive.seek(0)
        run("tar", "-xf", "-", "-C", dst, stdin=archive)
    if app == "crawl4ai":
        base = (dst / "upstream-version.txt").read_text().strip()
    else:
        base = re.search(r'^BASE = "([^"]+)"', (dst / "version.py").read_text(), re.M)[1]
    (dst / "build-version.txt").write_text(f"{base}+local.{revision[:12]}\n")
    (dst / "source-revision.txt").write_text(revision + "\n")
    run("/usr/bin/python3", "-m", "venv", dst / ".venv")
    python = dst / ".venv/bin/python"
    run(python, "-m", "pip", "--disable-pip-version-check", "install", "-r", dst / "requirements.lock")
    run(python, "-m", "pip", "check")
    return revision


def prepare_caddy(release):
    files = {}

    def copy_config(src, logical=None):
        logical = logical or src
        if logical in files:
            return files[logical]
        dst = release / "caddy" / str(logical).lstrip("/")
        files[logical] = dst
        text = src.read_text()

        def replace_import(match):
            path = Path(match[2])
            if path.is_relative_to(RELEASES):
                parts = path.relative_to(RELEASES).parts
                if len(parts) < 3 or parts[1] != "caddy":
                    raise RuntimeError(f"Unexpected release import: {path}")
                path = Path("/", *parts[2:])
            if path.is_relative_to("/data") or path == HOME / ".config/embedding-mcp/caddy-import.caddy":
                for app in APPS:
                    if path.is_relative_to(SOURCE[app]):
                        archived = release / app / path.relative_to(SOURCE[app])
                        break
                else:
                    archived = path
                target = copy_config(archived, path)
                return match[1] + str(target)
            return match[0]

        text = re.sub(r"(?m)^([ \t]*import[ \t]+)(/[^\s]+)", replace_import, text)
        for app in APPS:
            text = text.replace(f"{SOURCE[app]}/web", f"{release}/{app}/web")
            text = re.sub(rf"{re.escape(str(RELEASES))}/[^/\s]+/{app}/web",
                          f"{release}/{app}/web", text)
        text = text.replace("/data/service-logs/open-ontologies/caddy-live/access.log",
                            str(HOME / "caddy/logs/open-ontologies-access-mcp-host.log"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text)
        return dst

    return copy_config(CADDY)


def previous_compose():
    labels = json.loads(output("docker", "inspect", LIVE_CONTAINER, "--format", "{{json .Config.Labels}}"))
    paths = labels["com.docker.compose.project.config_files"].split(",")
    if len(paths) != 1 or not Path(paths[0]).is_file():
        raise RuntimeError("Expected the running SearXNG container to have one accessible Compose file")
    return Path(paths[0])


def check_cache_secret(config):
    current = json.loads(output("docker", "inspect", LIVE_CONTAINER, "--format", "{{json .Config.Env}}"))
    active = dict(item.split("=", 1) for item in current)
    candidate = json.loads(output("docker", "compose", "-p", "searxng-mcp-local",
                                  "-f", config, "config", "--format", "json"))
    expected = active.get("SEARXNG_SECRET")
    if not expected or candidate["services"]["searxng"]["environment"].get("SEARXNG_SECRET") != expected:
        raise RuntimeError("The existing SearXNG cache secret must be preserved")


def stage(secret):
    release = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d."), dir=RELEASES))
    baseline = {str(path): configuration_hash(path) for path in CONFIGS}
    previous = previous_compose()
    revisions = {app: prepare_app(app, release) for app in APPS}
    searx = release / "searxng"
    if secret is None:
        secret = previous.parent / "searxng/secret.env"
    if secret.stat().st_mode & 0o077:
        raise RuntimeError("SearXNG secret.env must be private")
    save(searx / "searxng/secret.env", secret.read_bytes())
    source_compose = (searx / "compose.yaml").read_text()
    updated, count = re.subn(r"(?m)^(    image: )searxng-mcp-cache:[^\s]+$",
                             rf"\g<1>searxng-mcp-cache:rootfs-{release.name.lower()}", source_compose)
    if count != 1:
        raise RuntimeError("SearXNG Compose image setting changed")
    config = searx / "compose.rootfs.yaml"
    config.write_text(updated)
    check_cache_secret(config)
    compose(config, "build", "--build-arg", f"SOURCE_REVISION={revisions['searxng'][:12]}", "searxng")
    caddy = prepare_caddy(release)
    run(CADDY_BIN, "validate", "--config", caddy, "--adapter", "caddyfile")
    (release / "ready.json").write_text(json.dumps({
        "baseline": baseline, "previous_compose": str(previous), "caddy": str(caddy),
    }))
    print(f"Staged release: {release}", flush=True)


def check_idle(app):
    url = (HOME / f".local/state/tunnel-client/health/{app}.url").read_text().strip()
    health = get_json(url + "/health?details=true")
    if not health["ready"] or health["components"]["dispatcher"]["details"]["active"] != 0:
        raise RuntimeError(f"{app} tunnel must be ready and idle")


def existing_cache_probe():
    # This query already exists on arm. A different cache status must be visible
    # to the operator rather than silently accepting a new cache.
    url = "http://127.0.0.1:8081/search?" + urlencode({
        "q": "searxng", "engines": "github", "language": "all", "format": "json",
    })
    result = get_json(url)
    cache = result.get("_cache", {})
    if cache.get("status") != "HIT" or not result.get("results"):
        raise RuntimeError("Expected the existing GitHub search cache entry")
    return cache["fetched_at"]


def service(*args):
    run("systemctl", "--user", *args)


def verify_http(release):
    for app, port in (("crawl4ai", 8784), ("searxng", 8781)):
        observed = get_json(f"http://127.0.0.1:{port}/healthz")
        expected = (release / app / "build-version.txt").read_text().strip()
        if observed["version"] != expected or observed["status"] != "ok":
            raise RuntimeError(f"Unexpected version or health from {app}")


def rewrite_service_unit(original: str, target_root: str, unit_label) -> str:
    lines = original.splitlines(keepends=True)
    wd_indices = [i for i, line in enumerate(lines) if re.match(r"^WorkingDirectory=", line)]
    exec_indices = [i for i, line in enumerate(lines) if re.match(r"^ExecStart=", line)]
    if len(wd_indices) != 1 or len(exec_indices) != 1:
        raise RuntimeError(f"Unexpected service paths in {unit_label}")
    wd_match = re.match(r"^WorkingDirectory=(/[^\s]+)\r?\n?$", lines[wd_indices[0]])
    exec_match = re.match(r"^ExecStart=(.+?)(\r?\n?)$", lines[exec_indices[0]])
    if not wd_match or not exec_match:
        raise RuntimeError(f"Unexpected service paths in {unit_label}")
    old_root = wd_match.group(1).rstrip("/")
    if not old_root:
        raise RuntimeError(f"Unexpected service paths in {unit_label}")
    try:
        tokens = shlex.split(exec_match.group(1))
    except ValueError as error:
        raise RuntimeError(f"Unexpected service paths in {unit_label}") from error
    prefix = old_root + "/"
    matched = [tok for tok in tokens if tok == old_root or tok.startswith(prefix)]
    if not 1 <= len(matched) <= 2:
        raise RuntimeError(f"Unexpected service paths in {unit_label}")
    for tok in tokens:
        if (tok.startswith("/data/") or tok.startswith(str(RELEASES) + "/")) and not (
            tok == old_root or tok.startswith(prefix)
        ):
            raise RuntimeError(f"Mixed service paths in {unit_label}")
    updated_tokens = [
        target_root if tok == old_root else (target_root + tok[len(old_root):] if tok.startswith(prefix) else tok)
        for tok in tokens
    ]
    lines[wd_indices[0]] = f"WorkingDirectory={target_root}" + ("\n" if lines[wd_indices[0]].endswith("\n") else "")
    lines[exec_indices[0]] = "ExecStart=" + shlex.join(updated_tokens) + exec_match.group(2)
    return "".join(lines)


def install_configs(release, metadata):
    pending = []
    for app, unit in zip(APPS, SERVICE_CONFIGS):
        updated_unit = rewrite_service_unit(unit.read_text(), str(release / app), unit)
        pending.append((unit, updated_unit.encode()))
    profile, count = re.subn(r'(?m)^(\s*command: "?)/[^"\s]+/run\.sh("?[ \t]*)$',
                             rf"\g<1>{release}/searxng/run.sh\g<2>", PROFILE.read_text())
    if count != 1:
        raise RuntimeError("Unexpected SearXNG tunnel command")
    pending.append((PROFILE, profile.encode()))
    pending.append((CADDY, Path(metadata["caddy"]).read_bytes()))
    bridge = (release / "crawl4ai/stdio_http_bridge.py").read_bytes()
    if bridge != BRIDGE.read_bytes():
        pending.append((BRIDGE, bridge))
    for path, content in pending:
        save(path, content)


def bridge_needs_restart(backup):
    if BRIDGE.read_bytes() != (backup / BRIDGE.name).read_bytes():
        return True
    info = {}
    raw = output(
        "systemctl", "--user", "show", "tunnel-client@crawl4ai.service",
        "--property=ActiveState,MainPID",
    )
    for line in raw.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            info[key] = value
    if info.get("ActiveState") != "active":
        return True
    try:
        main_pid = int(info.get("MainPID", "0"))
    except ValueError:
        return True
    if main_pid <= 0:
        return True
    try:
        proc_start_ns = Path(f"/proc/{main_pid}").stat().st_mtime_ns
        bridge_stat = BRIDGE.stat()
    except OSError:
        return True
    return max(bridge_stat.st_mtime_ns, bridge_stat.st_ctime_ns) >= proc_start_ns


def activate(release):
    release = release.resolve()
    if release.parent != RELEASES:
        raise RuntimeError("The release must be under the root filesystem deployment directory")
    metadata = json.loads((release / "ready.json").read_text())
    if previous_compose() != Path(metadata["previous_compose"]) or any(
        configuration_hash(Path(path)) != digest for path, digest in metadata["baseline"].items()
    ):
        raise RuntimeError("The production configuration changed since staging")
    for app in APPS:
        check_idle(app)
    check_cache_secret(release / "searxng/compose.rootfs.yaml")
    before = existing_cache_probe()
    backup = release / "rollback"
    backup.mkdir()
    for path in CONFIGS:
        save(backup / path.name, path.read_bytes())
    backend_attempted = False
    restarted_tunnels = []
    try:
        install_configs(release, metadata)
        service("daemon-reload")
        service("restart", *UNIT_NAMES)
        service("reload", "caddy.service")
        backend_attempted = True
        compose(release / "searxng/compose.rootfs.yaml", "up", "-d", "--no-build", "--no-deps", "--pull", "never", "searxng")
        if until(existing_cache_probe) != before:
            raise RuntimeError("The existing search retrieval time changed")
        until(lambda: verify_http(release))
        tunnels = ["searxng"]
        if bridge_needs_restart(backup):
            tunnels.append("crawl4ai")
        for app in tunnels:
            until(lambda: check_idle(app))
            restarted_tunnels.append(app)
            service("restart", f"tunnel-client@{app}.service")
            until(lambda: check_idle(app))
        pending = release / "active-link"
        pending.symlink_to(release)
        pending.replace(BASE / "current")
    except (Exception, KeyboardInterrupt):
        for path in CONFIGS:
            save(path, (backup / path.name).read_bytes())
        service("daemon-reload")
        if backend_attempted:
            compose(metadata["previous_compose"], "up", "-d", "--no-build", "--no-deps", "--pull", "never", "searxng")
        service("restart", *UNIT_NAMES)
        service("reload", "caddy.service")
        for app in restarted_tunnels:
            until(lambda: check_idle(app))
            service("restart", f"tunnel-client@{app}.service")
        raise
    print(f"Activated and verified: {release}")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest="operation", required=True)
    operations.add_parser("stage").add_argument("--searx-secret", type=Path)
    operations.add_parser("activate").add_argument("release", type=Path)
    args = parser.parse_args()
    RELEASES.mkdir(parents=True, exist_ok=True)
    if output("findmnt", "-n", "-o", "TARGET", "-T", RELEASES) != "/":
        raise RuntimeError("Release files must reside on the root filesystem")
    with (BASE / "deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.operation == "stage":
            stage(args.searx_secret)
        else:
            activate(args.release)


if __name__ == "__main__":
    main()
