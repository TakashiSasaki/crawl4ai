"""Exercise a staged wheel with private mounts, a private network and copied data."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener


def filesystem(path):
    return subprocess.check_output(["findmnt", "-n", "-o", "TARGET", "-T", path], text=True).strip()


def run_isolated(args):
    release, state = args.release.resolve(strict=True), args.state.resolve(strict=True)
    sdk_db = state / "sdk-base/.crawl4ai/crawl4ai.db"
    store_db = state / "content/content.sqlite3"
    home = Path.home()
    runtime = home / ".local/share/crawl4ai-runtime"
    for candidate, live_paths in (
        (sdk_db, [home / ".crawl4ai_cache/crawl4ai.db", runtime / "sdk/.crawl4ai/crawl4ai.db",
                  home / ".crawl4ai/crawl4ai.db"]),
        (store_db, [home / ".local/share/crawl4ai-mcp/content.sqlite3"]),
    ):
        if (not candidate.is_file() or candidate.resolve() != candidate
                or candidate.stat().st_nlink != 1 or filesystem(candidate) != "/"
                or any(live.exists() and candidate.samefile(live) for live in live_paths)):
            raise SystemExit("Supply private copies of both stores on the root filesystem.")
    script = release / "app/deploy/native-mcp/check_rootfs.py"
    if filesystem(script.resolve(strict=True)) != "/":
        raise SystemExit("Run the check from a staged root-filesystem release.")
    rollback_app = args.rollback_app.resolve(strict=True) if args.rollback_app else None
    if rollback_app and filesystem((rollback_app / "server.py").resolve(strict=True)) != "/":
        raise SystemExit("Select a previous HTTP adapter release on the root filesystem.")
    address = str(ipaddress.IPv4Address(args.fixture_ip))
    if not ipaddress.ip_address(address).is_global:
        raise SystemExit("Use a globally routable IPv4 address assigned to the operator's site.")
    with tempfile.TemporaryDirectory(prefix="mount-test-", dir=state) as monitor:
        # Only namespace setup is privileged. The release and test server run as
        # the invoking user. The fixture address exists solely on isolated lo.
        isolate = """
set -eu
test "$(readlink /proc/self/ns/mnt)" != "$1"
test "$(readlink /proc/self/ns/net)" != "$2"
test "$(findmnt -n -M /data -o PROPAGATION)" = private
cd /
ip link set lo up
ip address add "$6/32" dev lo
old=()
if test -n "$8"; then old=(--rollback-app "$8"); fi
runuser -u "$3" -- /usr/bin/python3 -I -B "$4/app/deploy/native-mcp/check_rootfs.py" \
  --inside "$7" --release "$4" --state "$5" --fixture-ip "$6" "${old[@]}" &
worker=$!
trap 'kill "$worker" 2>/dev/null || true' EXIT
while test ! -e "$7/ready"; do kill -0 "$worker" || { wait "$worker"; exit 1; }; sleep .1; done
umount -l /data
if mountpoint -q /data; then exit 1; fi
touch "$7/detached"
wait "$worker"
trap - EXIT
"""
        subprocess.run(["sudo", "-n", "unshare", "--mount", "--net", "--propagation", "private",
                        "bash", "-ec", isolate, "_", os.readlink("/proc/self/ns/mnt"),
                        os.readlink("/proc/self/ns/net"), subprocess.check_output(["id", "-un"], text=True).strip(),
                        str(release), str(state), address, monitor, str(rollback_app or "")], check=True)
    if not os.path.ismount("/data"):
        raise RuntimeError("Host mount state changed.")


class Page(BaseHTTPRequestHandler):
    hits = Counter()
    pdf_bytes = b""

    def do_GET(self):
        path = urlsplit(self.path).path
        self.hits[path] += 1
        if path == "/input.pdf" and self.pdf_bytes:
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(self.pdf_bytes)))
            self.end_headers()
            self.wfile.write(self.pdf_bytes)
            return
        status = 404 if path.startswith("/missing-") else 200
        body = (f"<html><head><title>Native check</title></head><body><article><h1>{path}</h1>"
                + "<p>日本語の検証用記事。 Independent native browser retrieval and extraction. </p>" * 60
                + "</article></body></html>").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def inside(args):
    release, state = args.release, args.state
    app = release / "app"
    runtime = Path.home() / ".local/share/crawl4ai-runtime"
    expected_sha = (release / "source-revision.txt").read_text().strip()
    upstream = (app / "integrations/mcp/upstream-version.txt").read_text().strip()
    expected = upstream + "+local." + expected_sha[:12]
    origin = "http://127.0.0.1:18784"
    http = build_opener(ProxyHandler({}))
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    test_home = args.inside / "home"
    test_home.mkdir(mode=0o700)
    env.update(HOME=str(test_home), CRAWL4AI_HTTP_PORT="18784", CRAWL4AI_PUBLIC_BASE_URL=origin,
               CRAWL4AI_CONTENT_DIR=str(state / "content"),
               CRAWL4_AI_BASE_DIRECTORY=str(state / "sdk-base"),
               PLAYWRIGHT_BROWSERS_PATH=str(runtime / "browsers/pw-1.66.0-pr-1.64.4"),
               HF_HUB_OFFLINE="1", LITELLM_LOCAL_MODEL_COST_MAP="True", PYTHONDONTWRITEBYTECODE="1")
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", 11235)) == 0:
            raise RuntimeError("The Docker backend is reachable in the test namespace.")

    def rpc(method, params, ident):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if ident is not None:
            message["id"] = ident
        request = Request(origin + "/mcp", data=json.dumps(message).encode(),
                          headers={"Content-Type": "application/json", "Accept": "application/json,text/event-stream"})
        with http.open(request, timeout=150) as response:
            return json.load(response)["result"] if ident is not None else {}

    def call(name, arguments):
        result = rpc("tools/call", {"name": name, "arguments": arguments}, 3)
        value = result.get("structuredContent")
        if result.get("isError"):
            code = (value or {}).get("error", {}).get("code", "unknown")
            raise RuntimeError(f"{name} failed ({code})")
        return value if value is not None else json.loads(result["content"][0]["text"])

    @contextlib.contextmanager
    def service(rollback=False):
        cmd = [app / ".venv/bin/crawl4ai-mcp"]
        service_env = env.copy()
        if rollback:
            cmd = [args.rollback_app / ".venv/bin/python", args.rollback_app / "server.py"]
            credential = args.inside / "fixture-auth"
            with open(credential, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as fp:
                fp.write("Bearer " + uuid.uuid4().hex)
            service_env["CRAWL4AI_AUTH_FILE"] = str(credential)
        with (state / "candidate.log").open("ab") as log:
            p = subprocess.Popen(cmd, cwd=runtime, env=service_env,
                                 stdout=log, stderr=log, start_new_session=True)
            try:
                deadline = time.monotonic() + 90
                while p.poll() is None and time.monotonic() < deadline:
                    try:
                        with http.open(origin + "/healthz", timeout=2) as response:
                            health = json.load(response)
                        break
                    except (OSError, URLError):
                        time.sleep(.2)
                else:
                    raise RuntimeError("Candidate did not become ready. See its private log.")
                assert health["status"] == "ok"
                assert health["upstream_transport"] == ("sse" if rollback else "native")
                if not rollback:
                    assert health["version"] == expected and health["upstream_status"] == "ok"
                init = rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "native-acceptance", "version": "1"}}, 1)
                assert init["serverInfo"]["version"] == health["version"]
                rpc("notifications/initialized", {}, None)
                if not rollback:
                    assert len(rpc("tools/list", {}, 2)["tools"]) == 9
                yield p
            finally:
                if p.poll() is None:
                    p.terminate()
                try:
                    p.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()

    def check_artifact(url, expected_digest):
        parsed = urlsplit(url)
        assert parsed.netloc == urlsplit(origin).netloc
        with http.open(url, timeout=10) as response:
            assert hashlib.sha256(response.read()).hexdigest() == expected_digest

    with contextlib.closing(sqlite3.connect(state / "content/content.sqlite3")) as db:
        doc_id, sample = db.execute("SELECT id, substr(text,1,160) FROM documents WHERE length(text)>160 LIMIT 1").fetchone()
        old_id, digest = db.execute("SELECT id,sha256 FROM artifacts LIMIT 1").fetchone()
    key = (state / "content/.download-key").read_bytes()
    token = hmac.new(key, old_id.encode(), hashlib.sha256).hexdigest()
    old_url = origin + "/artifacts/" + old_id + "?token=" + token
    mark = uuid.uuid4().hex
    with ThreadingHTTPServer((args.fixture_ip, 0), Page) as fixture:
        thread = threading.Thread(target=fixture.serve_forever, daemon=True)
        thread.start()
        site = f"http://{args.fixture_ip}:{fixture.server_port}"

        def fresh(phase):
            path = f"/{phase}-{mark}"
            assert Page.hits[path] == 0
            doc = call("md", {"url": site + path, "filter_type": "raw", "chunk_size": 450})
            assert Page.hits[path] > 0 and path in doc["content"] and doc["has_more"]
            assert call("read_document", {"document_id": doc_id, "chunk_size": 160})["content"] == sample
            check_artifact(old_url, digest)
            print(phase, "fresh_origin_and_old_stores_ok", flush=True)
            return doc

        with service():
            fresh("mounted")
            args.inside.joinpath("ready").touch()
            while not args.inside.joinpath("detached").exists():
                time.sleep(.1)
            assert not os.path.ismount("/data") and not Path("/data/crawl4ai").exists()
            warm = fresh("warm")
            cached_url = site + "/cache-" + mark
            call("crawl", {"urls": [cached_url], "crawler_config": {"cache_mode": "enabled"}})
            with contextlib.closing(sqlite3.connect(state / "sdk-base/.crawl4ai/crawl4ai.db")) as db:
                assert db.execute("SELECT success FROM crawled_data WHERE url=?", (cached_url,)).fetchone() == (1,)
            pdf = call("pdf", {"url": site + "/pdf-" + mark})
            check_artifact(pdf["download_url"], pdf["sha256"])
            with http.open(pdf["download_url"], timeout=10) as response:
                Page.pdf_bytes = response.read()
        with service():
            fresh("cold")
            assert call("read_document", {"document_id": warm["document_id"], "chunk_size": 450})["content"] == warm["content"]
            check_artifact(pdf["download_url"], pdf["sha256"])
            assert call("ask", {"query": "markdown", "chunk_size": 200})["returned_chars"] > 0
            image = call("screenshot", {"url": site + "/png-" + mark})
            check_artifact(image["download_url"], image["sha256"])
            extracted = call("crawl", {"urls": [site + "/input.pdf"], "crawler_config": {
                "cache_mode": "disabled", "scraping_strategy": {
                    "type": "PDFContentScrapingStrategy", "params": {}}}})
            if "results" not in extracted:
                chunks = [extracted["content"]]
                offset = extracted["next_offset"]
                while offset is not None:
                    more = call("read_document", {"document_id": extracted["document_id"], "offset": offset})
                    chunks.append(more["content"])
                    offset = more["next_offset"]
                extracted = json.loads("".join(chunks))
            row = extracted["results"][0]
            assert Page.hits["/input.pdf"] and row["success"] and "Independent" in row["markdown"]["raw_markdown"]
            print("Pinned PDF input extracted through the native SDK", flush=True)
            subprocess.run([app / ".venv/bin/python", app / "integrations/mcp/verify.py",
                            "--url", origin + "/mcp", "--crawl-url", site + "/contract-" + mark,
                            "--check-stdio", "--stdio-script", app / "integrations/mcp/stdio_http_bridge.py",
                            "--stdio-url", origin + "/mcp", "--artifacts", "--extraction", "--followup", "--research"],
                           env=env, cwd=runtime, check=True)
        compat_path = "/compat-" + mark
        subprocess.run([app / ".venv/bin/python", "-I", app / "deploy/native-mcp/check_compat.py",
                        "--state", state, "--fixture-url", site + compat_path],
                       env=env, cwd=runtime, check=True)
        assert Page.hits[compat_path] == 3
        if args.rollback_app:
            with service(rollback=True):
                for ident, size, content in ((doc_id, 160, sample),
                                              (warm["document_id"], 450, warm["content"])):
                    assert call("read_document", {"document_id": ident, "chunk_size": size})["content"] == content
                check_artifact(old_url, digest)
                check_artifact(pdf["download_url"], pdf["sha256"])
                print("Previous HTTP release read old and new documents and signed artifacts", flush=True)
        fixture.shutdown()
        print("Native rootfs continuity and cold restart verified", expected_sha, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--fixture-ip", required=True)
    parser.add_argument("--rollback-app", type=Path, help="Previous root-filesystem HTTP adapter directory")
    parser.add_argument("--inside", type=Path, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.inside:
        inside(options)
    else:
        run_isolated(options)
