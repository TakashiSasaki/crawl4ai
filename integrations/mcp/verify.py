#!/usr/bin/env python3
"""Bounded real-service acceptance; never print document bodies or artifact tokens."""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import uuid

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client


def data(result):
    if result.isError:
        raise RuntimeError("Tool returned isError; inspect private service diagnostics.")
    return result.structuredContent or json.loads(result.content[0].text)


async def verify_followup(session):
    """A self-contained delayed DOM fixture exercises the real browser/backend."""
    marker = "followup" + uuid.uuid4().hex
    paragraph = ("Rendered article body with useful research context. " * 25) + marker
    delayed = ('<article><h1>' + marker + '</h1><p>' + paragraph + '</p>'
               '<a class="ready" href="story">' + marker + '</a><a>Missing link</a></article>')
    fixture = ('raw:<html><head><base href="https://example.com/followup/"></head><body>'
               '<p>Loading fixture.</p><div id="results"></div><script>setTimeout(() => {'
               'document.getElementById("results").innerHTML=' + json.dumps(delayed)
               + ';}, 300);</script></body></html>')
    paired_args = {"url": fixture, "css_selector": "#results a", "attributes": ["text", "href"]}
    before = data(await session.call_tool("extract_by_selector", paired_args))
    assert before["total_matches"] == 0
    waited = data(await session.call_tool("extract_by_selector", {
        **paired_args, "wait_for_selector": ".ready", "wait_timeout_ms": 3000}))
    assert waited["items"] == [{"text": marker, "href": "https://example.com/followup/story"},
                                {"text": "Missing link", "href": None}]
    assert waited["cache_read"] is False
    schema = {"type": "array", "x-selector": "#results a", "items": {"type": "object", "properties": {
        "title": {"type": "string"}, "url": {"type": "string", "x-attribute": "href"}}, "required": ["title"]}}
    extracted = data(await session.call_tool("extract_json", {
        "url": fixture, "wait_for_selector": ".ready", "json_schema": schema}))
    assert len(extracted["data"]) == 2 and extracted["data"][0] == {"title": marker, "url": "story"}
    for filtering in ("raw", "fit", "bm25"):
        args = {"url": fixture, "filter_type": filtering, "wait_for_selector": ".ready", "chunk_size": 4000}
        if filtering == "bm25": args["query"] = marker
        value = data(await session.call_tool("md", args))
        assert marker in value["content"] and value["expires_at"] is None
    delayed_only = data(await session.call_tool("extract_by_selector", {
        **paired_args, "wait_for_selector": "body", "delay_seconds": 0.7}))
    assert delayed_only["total_matches"] == 2
    timeout = await session.call_tool("extract_by_selector", {
        **paired_args, "wait_for_selector": "#never-" + marker, "wait_timeout_ms": 100})
    assert timeout.isError and timeout.structuredContent["error"]["code"] == "wait_timeout"
    unknown = await session.call_tool("md", {"url": "https://example.com/", "limit": 1})
    assert unknown.isError and unknown.structuredContent["error"]["unknown_parameters"] == ["limit"]
    missing = await session.call_tool("read_document", {"document_id": "0" * 64})
    assert missing.isError and missing.structuredContent["error"]["code"] == "document_not_found"
    return {"dynamic_pairs": 2, "css_and_delay_wait_verified": True, "json_wait_verified": True,
            "markdown_wait_modes": ["raw", "fit", "bm25"], "wait_timeout_classified": True,
            "argument_recovery_verified": True, "indefinite_document_retention_disclosed": True}


async def verify_research(session):
    html = ('raw:<html><body><article><h1>Research fixture</h1><p>Product specifications.</p>'
            '<a href="https://example.com/product?id=16&utm_source=ads">Buy product</a>'
            '<a href="https://aax-fe.amazon.co.jp/x/c/' + 'x'*800 + '">Sponsored product</a>'
            '<table><tr><th>Capacity</th></tr><tr><td>16 TB</td></tr></table></article></body></html>')
    cleaned = data(await session.call_tool("md", {"url": html, "filter_type": "raw", "strip_tracking_urls": True}))
    assert 'utm_source' not in cleaned['content'] and 'aax-fe' not in cleaned['content']
    assert '16 TB' in cleaned['content'] and 'id=16' in cleaned['content']
    original = data(await session.call_tool('read_document', {'document_id':cleaned['original_document_id']}))
    assert 'utm_source' in original['content'] and 'aax-fe' in original['content']
    selected = data(await session.call_tool('extract_by_selector', {
        'url':html, 'css_selector':'article', 'output_format':'markdown', 'strip_tracking_urls':True}))
    assert selected['output_format']=='markdown'
    content=selected['items'][0]
    assert '# Research fixture' in content and '| Capacity |' in content and 'utm_source' not in content
    return {'markdown_cleanup':cleaned['cleanup'], 'original_snapshot_readable':True,
            'selector_markdown_tables_and_links_verified':True}


async def main(args):
    logging.getLogger("httpx").setLevel(logging.WARNING)
    report={"checked_at":datetime.now(timezone.utc).isoformat(),"url":args.url}
    async with httpx.AsyncClient(timeout=150,trust_env=False) as client:
        async with streamable_http_client(args.url,http_client=client) as (read,write,_):
            async with ClientSession(read,write) as session:
                init=await session.initialize()
                catalog=await session.list_tools(); names={tool.name for tool in catalog.tools}
                assert {"md","html","pdf","screenshot","crawl","ask","read_document","extract_by_selector","extract_json"}<=names
                assert "execute_js" not in names
                read_only_names={"md","html","pdf","screenshot","crawl","ask","read_document","extract_by_selector","extract_json"}
                for tool in catalog.tools:
                    if tool.name in read_only_names:
                        assert tool.annotations is not None and tool.annotations.readOnlyHint is True
                        assert tool.annotations.destructiveHint is False
                        assert tool.annotations.openWorldHint is (tool.name not in {"ask","read_document"})
                        assert "Read-only" in tool.description
                report.update({"version":init.serverInfo.version,"tool_names":sorted(names)})
                report["read_only_tools"]=sorted(read_only_names)
                first=data(await session.call_tool("md",{"url":args.crawl_url,"filter_type":"raw","chunk_size":200}))
                assert first["returned_chars"]<=200 and first["total_chars"]>40
                assert first["expires_at"] is None
                report["document_id"]=first["document_id"]
                report["document_total_chars"]=first["total_chars"]
                offset=first["next_offset"]
                full=first["content"]
                while offset is not None:
                    more=data(await session.call_tool("read_document",{"document_id":first["document_id"],"offset":offset}))
                    full+=more["content"];offset=more["next_offset"]
                assert len(full)==first["total_chars"]
                report["pagination_reconstructed"]=True
                if args.check_stdio:
                    command=StdioServerParameters(command="/usr/bin/python3",args=[args.stdio_script],
                        env={"CRAWL4AI_HTTP_BRIDGE_URL":args.stdio_url})
                    async with stdio_client(command) as streams:
                        async with ClientSession(*streams) as stdio:
                            await stdio.initialize()
                            assert (await stdio.list_tools()).model_dump()==catalog.model_dump()
                            part=data(await stdio.call_tool("read_document",{"document_id":first["document_id"],"chunk_size":100}))
                            assert part["content"]==full[:100]
                            error=await stdio.call_tool("execute_js",{})
                            assert error.isError
                            report["stdio_catalog_and_snapshot_parity"]=True
                if args.followup:
                    report["followup"] = await verify_followup(session)
                if args.research:
                    report['research'] = await verify_research(session)
                if args.artifacts:
                    artifact=data(await session.call_tool("pdf",{"url":args.crawl_url}))
                    assert "base64" not in artifact and artifact["page_count"]>=1
                    response=await client.get(artifact["download_url"])
                    response.raise_for_status()
                    assert hashlib.sha256(response.content).hexdigest()==artifact["sha256"]
                    assert len(response.content)==artifact["size_bytes"]
                    unsigned=artifact["download_url"].split("?",1)[0]
                    assert (await client.get(unsigned)).status_code==404
                    report["artifact"]={key:artifact[key] for key in ("artifact_id","size_bytes","page_count","sha256")}
                    report["artifact_bytes_and_access_verified"]=True
                if args.extraction:
                    css=data(await session.call_tool("extract_by_selector",{"url":args.crawl_url,"css_selector":"title"}))
                    assert css["items"] and css["items"][0].strip()
                    schema={"type":"object","properties":{"page_title":{"type":"string","x-selector":"title"}},"required":["page_title"]}
                    structured=data(await session.call_tool("extract_json",{"url":args.crawl_url,"base_selector":"html","json_schema":schema}))
                    assert structured["data"]["page_title"]==css["items"][0]
                    report["css_and_schema_extraction_verified"]=True
                error=await session.call_tool("md",{"url":"file:///not-a-network-url"})
                assert error.isError
                report["backend_error_is_error"]=True
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url",default="http://127.0.0.1:8784/mcp")
    parser.add_argument("--crawl-url",default="https://example.com/")
    parser.add_argument("--check-stdio",action="store_true")
    parser.add_argument("--stdio-script",default="/home/ubuntu/crawl4ai-service/sse_stdio_bridge.py")
    parser.add_argument("--stdio-url",default="http://127.0.0.1:8784/mcp")
    parser.add_argument("--artifacts",action="store_true")
    parser.add_argument("--extraction",action="store_true")
    parser.add_argument("--followup",action="store_true",help="Verify delayed DOM, paired attributes, waiting Markdown and recovery errors against the real backend")
    parser.add_argument("--research",action="store_true",help="Verify URL cleanup, original snapshots and Markdown selector blocks")
    parser.add_argument("--output",type=Path)
    asyncio.run(main(parser.parse_args()))
