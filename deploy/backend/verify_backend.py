#!/usr/bin/env python3
"""Exercise the deployed REST API and a real MCP SSE session without logging secrets."""
import json
import os
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

BASE = "http://127.0.0.1:11235"
SOURCE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("CRAWL4AI_SERVICE_DIR", str(SOURCE))).expanduser()
OUT = Path(os.environ.get("CRAWL4AI_VERIFY_DIR", str(ROOT / "verification"))).expanduser()
OUT.mkdir(parents=True, exist_ok=True, mode=0o700)
TOKEN = dict(line.split("=", 1) for line in (ROOT / ".env").read_text().splitlines() if line)["CRAWL4AI_API_TOKEN"]
AUTH = {"Authorization": "Bearer " + TOKEN}
report = {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def request(path, body=None, authenticated=True):
    headers = dict(AUTH) if authenticated else {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = Request(urljoin(BASE, path), data=None if body is None else json.dumps(body).encode(), headers=headers)
    try:
        with urlopen(req, timeout=100) as response:
            data = response.read()
            if not data:
                return response.status, None
            if "application/json" in response.headers.get("Content-Type", ""):
                return response.status, json.loads(data)
            return response.status, data.decode()
    except HTTPError as error:
        return error.code, error.read().decode()


status, health = request("/health", authenticated=False)
assert status == 200 and health["status"] in ("ok", "healthy"), (status, health)
report["health"] = health
print("Health:", health)
for path, body in (("/md", {"url": "https://example.com"}), ("/mcp/sse", None)):
    status, _ = request(path, body, authenticated=False)
    assert status in (401, 403), (path, status)
    report.setdefault("unauthenticated", {})[path] = status
print("Unauthenticated REST and MCP access rejected.")

request_file = OUT / "crawl-request.json"
if not request_file.exists():
    request_file = SOURCE / "crawl-request.json"
payload = json.loads(request_file.read_text())
status, crawl = request("/crawl", payload)
assert status == 200, f"REST crawl returned HTTP {status}"
assert crawl.get("success") is True, "REST crawl did not report success"
result = crawl["results"][0]
assert result["success"] is True, result.get("error_message")
markdown = result["markdown"]
if isinstance(markdown, dict):
    markdown = markdown.get("raw_markdown", "")
assert len(markdown) > 50, "REST crawl returned insufficient Markdown"
(OUT / "example.md").write_text(markdown)
report["rest_crawl"] = {"success": True, "url": result["url"], "markdown_chars": len(markdown)}
print("REST crawl: Markdown retrieved,", len(markdown), "characters.")


def event(stream):
    kind, data = "message", []
    while True:
        line = stream.readline()
        if not line:
            raise RuntimeError("SSE stream closed unexpectedly")
        line = line.decode().rstrip("\r\n")
        if not line:
            if data:
                return kind, "\n".join(data)
            kind = "message"
        elif line.startswith("event:"):
            kind = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())


with urlopen(Request(BASE + "/mcp/sse", headers={**AUTH, "Accept": "text/event-stream"}), timeout=100) as stream:
    assert stream.status == 200 and "text/event-stream" in stream.headers.get("Content-Type", "")
    kind, endpoint = event(stream)
    assert kind == "endpoint", (kind, endpoint)
    message_url = urljoin(BASE, endpoint)
    assert urlsplit(message_url).netloc == urlsplit(BASE).netloc

    def rpc(method, params=None, rpc_id=None):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if rpc_id is not None:
            body["id"] = rpc_id
        status, response = request(message_url, body)
        assert status == 202, (status, response)
        if rpc_id is not None:
            while True:
                kind, data = event(stream)
                message = json.loads(data)
                if message.get("id") == rpc_id:
                    assert "error" not in message, message
                    return message["result"]

    init = rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "crawl4ai-local-verification", "version": "1.0"}}, 1)
    rpc("notifications/initialized")
    tools = rpc("tools/list", {}, 2)["tools"]
    (OUT / "mcp-tools.json").write_text(json.dumps(tools, indent=2))
    names = [tool["name"] for tool in tools]
    assert {"md", "screenshot", "pdf", "crawl"}.issubset(names), names
    print("MCP initialized; tools:", ", ".join(names))
    response = rpc("tools/call", {"name": "md", "arguments": {"url": "https://example.com", "f": "raw"}}, 3)
    assert not response.get("isError"), response
    content = [json.loads(item["text"]) for item in response["content"] if item["type"] == "text"]
    assert any(isinstance(item, dict) and len(item.get("markdown", "")) > 50 for item in content), "MCP returned insufficient Markdown"
    report["mcp"] = {"sse_status": 200, "content_type": stream.headers["Content-Type"], "server": init["serverInfo"], "protocol": init["protocolVersion"], "tools": names, "md_call_success": True}
    print("MCP md tool: Markdown retrieved successfully.")

(OUT / "local-checks.json").write_text(json.dumps(report, indent=2))
print("Saved verification/local-checks.json")
