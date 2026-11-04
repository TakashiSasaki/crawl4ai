#!/usr/bin/env python3
"""Relay MCP JSON-RPC between stdio and Crawl4AI's authenticated legacy SSE."""
import json
import os
from pathlib import Path
import sys
import threading
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

BASE = "http://127.0.0.1:11235"
TOKEN_FILE = Path(__file__).resolve().parent / ".mcp-authorization"


def events(stream):
    kind, data = "message", []
    while True:
        line = stream.readline()
        if not line:
            raise RuntimeError("upstream SSE stream closed")
        line = line.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                yield kind, "\n".join(data)
            kind, data = "message", []
        elif line.startswith("event:"):
            kind = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())


def main():
    auth = {"Authorization": TOKEN_FILE.read_text().strip()}
    stream = urlopen(Request(BASE + "/mcp/sse", headers={**auth, "Accept": "text/event-stream"}), timeout=130)
    if "text/event-stream" not in stream.headers.get("Content-Type", ""):
        raise RuntimeError("upstream did not return SSE")
    incoming = events(stream)
    kind, endpoint = next(incoming)
    if kind != "endpoint":
        raise RuntimeError("upstream did not advertise a message endpoint")
    endpoint = urljoin(BASE, endpoint)
    if urlsplit(endpoint).netloc != urlsplit(BASE).netloc or urlsplit(endpoint).scheme != "http":
        raise RuntimeError("upstream advertised an unexpected origin")

    def receive():
        try:
            for kind, data in incoming:
                if kind == "message":
                    message = json.loads(data)
                    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
        except Exception as error:
            # Do not log upstream bodies, session identifiers, or credentials.
            print("Crawl4AI SSE receive failed: " + type(error).__name__, file=sys.stderr, flush=True)
            os._exit(1)

    threading.Thread(target=receive, daemon=True).start()
    for line in sys.stdin:
        if not line.strip():
            continue
        # Keep stdout exclusively for JSON-RPC responses and notifications.
        message = json.loads(line)
        body = json.dumps(message).encode("utf-8")
        with urlopen(Request(endpoint, data=body, headers={**auth, "Content-Type": "application/json"}), timeout=100) as response:
            if response.status != 202:
                raise RuntimeError("upstream rejected a JSON-RPC message")
            response.read()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("Crawl4AI SSE bridge failed: " + type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
