#!/usr/bin/env python3
"""Qualify HTTP and the existing stdio bridge without printing payloads or secrets."""
import argparse
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

AUTH_FILE = Path("/home/ubuntu/crawl4ai-service/.mcp-authorization")
STDIO_BRIDGE = "/home/ubuntu/crawl4ai-service/sse_stdio_bridge.py"


def useful_markdown(result) -> int:
    if result.isError:
        raise RuntimeError("MCP tool returned isError")
    values = [json.loads(item.text) for item in result.content if item.type == "text"]
    if not values or any(value.get("success") is False or value.get("error") for value in values):
        raise RuntimeError("Crawl4AI response reported an error")
    length = sum(len(value.get("markdown", "")) for value in values)
    if length < 40:
        raise RuntimeError("Crawl4AI returned insufficient Markdown")
    return length


async def main(args):
    logging.getLogger("mcp.client.sse").setLevel(logging.CRITICAL)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # Compare discovery with the authenticated, already-running SSE backend.
    async with sse_client("http://127.0.0.1:11235/mcp/sse", headers={
        "Authorization": AUTH_FILE.read_text().strip(),
    }, timeout=10) as streams:
        async with ClientSession(*streams) as direct:
            await direct.initialize()
            upstream_catalog = (await direct.list_tools()).model_dump(by_alias=True, exclude_none=True)

    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "url": args.url}
    async with httpx.AsyncClient(timeout=150, trust_env=False) as client:
        async with streamable_http_client(args.url, http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                catalog = (await session.list_tools()).model_dump(by_alias=True, exclude_none=True)
                if catalog != upstream_catalog:
                    raise RuntimeError("HTTP tool catalog differs from upstream")
                report.update({"server": init.serverInfo.model_dump(),
                               "tool_names": [item["name"] for item in catalog["tools"]],
                               "catalog_matches_upstream": True})
                if args.check_stdio:
                    async with stdio_client(StdioServerParameters(command="/usr/bin/python3", args=[STDIO_BRIDGE])) as streams:
                        async with ClientSession(*streams) as stdio:
                            await stdio.initialize()
                            if (await stdio.list_tools()).model_dump(by_alias=True, exclude_none=True) != upstream_catalog:
                                raise RuntimeError("Existing stdio catalog differs from upstream")
                            http_result, stdio_result = await asyncio.gather(
                                session.call_tool("md", {"url": args.crawl_url, "f": "raw"}),
                                stdio.call_tool("md", {"url": args.crawl_url, "f": "raw"}),
                            )
                            report["http_markdown_chars"] = useful_markdown(http_result)
                            report["stdio_markdown_chars"] = useful_markdown(stdio_result)
                            report["parallel_http_stdio_success"] = True
                else:
                    result = await session.call_tool("md", {"url": args.crawl_url, "f": "raw"})
                    report["http_markdown_chars"] = useful_markdown(result)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8784/mcp")
    parser.add_argument("--crawl-url", default="https://example.com/")
    parser.add_argument("--check-stdio", action="store_true")
    parser.add_argument("--output", type=Path)
    asyncio.run(main(parser.parse_args()))
