#!/usr/bin/env python3
"""Keep ChatGPT's existing stdio entrypoint connected to the common HTTP facade."""
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, ProxyHandler, build_opener


def main():
    url = os.environ.get("CRAWL4AI_HTTP_BRIDGE_URL", "http://127.0.0.1:8784/mcp")
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "::1", "localhost") or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("The stdio bridge target must be a loopback HTTP URL.")
    opener = build_opener(ProxyHandler({}))
    protocol = "2025-11-25"
    output_lock = threading.Lock()
    state_lock = threading.Lock()

    def emit(result):
        with output_lock:
            print(json.dumps(result, ensure_ascii=False), flush=True)

    def forward(message):
        nonlocal protocol
        try:
            with state_lock:
                request_protocol = protocol
            request = Request(url, data=json.dumps(message).encode(), headers={
                "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": request_protocol,
            })
            try:
                response = opener.open(request, timeout=150)
            except HTTPError as error:
                response = error
            with response:
                body = response.read()
            if "id" not in message:
                return
            result = json.loads(body)
            if result.get("id") != message["id"]:
                raise ValueError("MCP response ID did not match")
            if message.get("method") == "initialize" and "result" in result:
                with state_lock:
                    protocol = result["result"]["protocolVersion"]
        except Exception as error:
            print("Crawl4AI HTTP bridge request failed ("+type(error).__name__+")", file=sys.stderr, flush=True)
            if "id" not in message:
                return
            result = {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32603, "message": "The local MCP service is unavailable."}}
        emit(result)

    with ThreadPoolExecutor(max_workers=4) as workers:
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError("Expected a JSON-RPC object")
            except (ValueError, TypeError):
                emit({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON-RPC input."}})
                continue
            workers.submit(forward, message)


if __name__ == "__main__":
    main()
