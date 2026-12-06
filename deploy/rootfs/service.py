#!/usr/bin/python3
"""Stage and activate one service or static asset snapshot from Git."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.request import urlopen

HOME = Path.home()
BASE = HOME / ".local/share/service-rootfs"
UNITS = HOME / ".config/systemd/user"


def run(*args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def output(*args):
    return run(*args, stdout=subprocess.PIPE, text=True).stdout.strip()


def save(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(content)
        temporary = Path(handle.name)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def stage(src, recipe_dir, revision):
    commit = output("git", "-C", src, "rev-parse", "--verify", f"{revision}^{{commit}}")
    recipe = json.loads(output("git", "-C", src, "show", f"{commit}:{recipe_dir}/service.json"))
    name = recipe["name"]
    if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise ValueError("Invalid release name")
    parent = BASE / "releases" / name
    parent.mkdir(parents=True, exist_ok=True)
    release = Path(tempfile.mkdtemp(prefix=commit[:12] + ".", dir=parent))
    source = release / "app"
    source.mkdir()
    with tempfile.TemporaryFile() as archive:
        run("git", "-C", src, "archive", commit, stdout=archive)
        archive.seek(0)
        run("tar", "-xf", "-", "-C", source, stdin=archive)
    (release / "source-revision.txt").write_text(commit + "\n")
    env = {**os.environ, "ROOTFS_SOURCE": str(src), "ROOTFS_REVISION": commit}
    if requirements := recipe.get("requirements"):
        run("/usr/bin/python3", "-m", "venv", source / ".venv")
        python = source / ".venv/bin/python"
        run(python, "-m", "pip", "--disable-pip-version-check", "install", "-r", source / requirements)
        if recipe.get("install_project"):
            run(python, "-m", "pip", "install", "--no-deps", source)
        run(python, "-m", "pip", "check")
    if build := recipe.get("build"):
        run("bash", source / build, cwd=source, env=env)
    (release / "ready.json").write_text(json.dumps(recipe))
    print(f"Staged release: {release}", flush=True)


def expand(value, source, revision):
    return value.replace("@APP@", str(source)).replace("@HOME@", str(HOME)).replace("@REVISION@", revision)


def identity_check(url, expected_status):
    with urlopen(url, timeout=3) as response:
        if response.status != expected_status:
            raise RuntimeError(f"Unexpected HTTP {response.status} from {url}")


def wait_health(url, code):
    for attempt in range(30):
        try:
            identity_check(url, code)
            return
        except (OSError, RuntimeError):
            if attempt == 29:
                raise
            time.sleep(1)


def idle(profile):
    health = HOME / f".local/state/tunnel-client/health/{profile}.url"
    with urlopen(health.read_text().strip() + "/health?details=true", timeout=4) as response:
        if json.load(response)["components"]["dispatcher"]["details"]["active"] != 0:
            raise RuntimeError(f"Wait for the {profile} dispatcher to become idle")


def activate(args):
    release = args.release.resolve()
    if not release.is_relative_to(BASE / "releases"):
        raise RuntimeError("Select a staged release under the root filesystem directory")
    source = release / "app"
    recipe = json.loads((release / "ready.json").read_text())
    unit = recipe.get("unit")
    if unit is None and not args.caddy_file:
        raise RuntimeError("A static snapshot needs a Caddy file and its current web root")
    if unit and args.static_only:
        unit = None
    rev = (release / "source-revision.txt").read_text().strip()[:12]
    def value(text):
        return expand(text, source, rev)

    changes = {}
    if unit:
        for path in recipe.get("required_state", []):
            if not Path(value(path)).exists():
                raise RuntimeError(f"Prepare persistent service state first: {value(path)}")
        dropin = UNITS / f"{unit}.d/90-rootfs-release.conf"
        lines = ["[Unit]", "RequiresMountsFor=", "[Service]",
                 f"WorkingDirectory={value(recipe.get('working_directory', '@APP@'))}", "ExecStart=",
                 "ExecStart=" + " ".join(json.dumps(value(token)) for token in recipe["command"])]
        lines += ["Environment=" + json.dumps(value(item)) for item in recipe.get("environment", [])]
        changes[dropin] = ("\n".join(lines) + "\n").encode()
    if args.caddy_file:
        current = args.caddy_file.read_text()
        if not args.old_web or not recipe.get("web"):
            raise RuntimeError("Supply the exact old web root and a release with web assets")
        pattern = rf"(?<!\S){re.escape(args.old_web)}(?=[\s]|$)"
        updated, count = re.subn(pattern, lambda _: value(recipe["web"]), current)
        if not count:
            raise RuntimeError(f"Web root was not found in {args.caddy_file}")
        changes[args.caddy_file] = updated.encode()

    profile = recipe.get("stdio_profile") if unit else None
    if profile:
        idle(profile)
        config = HOME / f".config/tunnel-client/{profile}.yaml"
        text, count = re.subn(recipe["stdio_pattern"], lambda _: value(recipe["stdio_entry"]), config.read_text())
        if count != 1:
            raise RuntimeError(f"Unexpected entry point in the {profile} profile")
        changes[config] = text.encode()

    rollback = release / "rollback"
    rollback.mkdir()
    previous = {}
    for i, path in enumerate(changes):
        previous[path] = path.read_bytes() if path.exists() else None
        if previous[path] is not None:
            save(rollback / str(i), previous[path])
    save(rollback / "paths.json", json.dumps({str(i): str(p) for i, p in enumerate(changes)}).encode())
    tunnel_attempted = False
    try:
        for path, content in changes.items():
            save(path, content)
        if args.caddy_file:
            run(HOME / ".local/bin/caddy", "validate", "--config", HOME / "caddy/Caddyfile", "--adapter", "caddyfile")
        if unit:
            run("systemctl", "--user", "daemon-reload")
            run("systemctl", "--user", "restart", unit)
            wait_health(recipe["health"], recipe.get("health_status", 200))
        if args.caddy_file:
            run("systemctl", "--user", "reload", "caddy.service")
        if profile:
            idle(profile)
            tunnel_attempted = True
            run("systemctl", "--user", "restart", f"tunnel-client@{profile}.service")
        print(f"Activated {release}")
    except (Exception, KeyboardInterrupt):
        for path, content in previous.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                save(path, content)
        if unit:
            run("systemctl", "--user", "daemon-reload")
            run("systemctl", "--user", "restart", unit)
        if args.caddy_file:
            run("systemctl", "--user", "reload", "caddy.service")
        if tunnel_attempted:
            idle(profile)
            run("systemctl", "--user", "restart", f"tunnel-client@{profile}.service")
        raise


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest="operation", required=True)
    preparation = operations.add_parser("stage")
    preparation.add_argument("source", type=Path)
    preparation.add_argument("recipe_dir")
    preparation.add_argument("--revision", default="HEAD")
    activation = operations.add_parser("activate")
    activation.add_argument("release", type=Path)
    activation.add_argument("--caddy-file", type=Path)
    activation.add_argument("--old-web")
    activation.add_argument("--static-only", action="store_true")
    args = parser.parse_args()
    BASE.mkdir(parents=True, exist_ok=True)
    if output("findmnt", "-n", "-o", "TARGET", "-T", BASE) != "/":
        raise RuntimeError("The release directory must be on the root filesystem")
    with (BASE / "deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.operation == "stage":
            stage(args.source.resolve(), args.recipe_dir, args.revision)
        else:
            activate(args)


if __name__ == "__main__":
    main()
