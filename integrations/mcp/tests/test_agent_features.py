import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
import socket
import tempfile
import unittest
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession, StdioServerParameters, types as t
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from pypdf import PdfWriter

from agent_tools import AgentService, validate_extraction_schema
from content_store import ContentStore
from documents import document_view, headings, bm25_context
from server import Settings, create_app
from test_transport import FixtureBackend, serve


MARKDOWN = "# Overview\n\n" + ("日本語と😀の本文です。" * 16000) + "\n\n## History\n\nRetained history.\n\n### Detail\n\nMore context.\n\n# End\n\nLast paragraph."
HTML = """<html><head><title>Fixture page</title></head><body>
<h1>Products</h1><div class="product"><b class="name">Apple</b><span class="price">12</span><a href="/apple">more</a></div>
<div class="product"><b class="name">Pear</b><span class="price">23</span><a href="/pear">more</a></div></body></html>"""
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jQn8AAAAASUVORK5CYII=")


class NativeBackend(FixtureBackend):
    def __init__(self):
        super().__init__()
        writer=PdfWriter(); writer.add_blank_page(width=72,height=72)
        output=BytesIO(); writer.write(output); self.pdf=output.getvalue()
        self.markdown=MARKDOWN
        self.fit_markdown=None
        self.html=HTML
        self.redirected_url=None
        self.redirected_status_code=None
        self.crawl_error=None
        self.crawl_status_code=200
        self.crawl_stats=None
        self.crawl_url_overrides={}
        url={"type":"string"}
        self.tools=[t.Tool(name="md",inputSchema={"type":"object","properties":{
            "url":url,"f":{"type":"string","enum":["raw","fit","bm25","llm"]},
            "q":{"type":["string","null"]},"c":{"type":["string","null"]}},"required":["url"]}),
            t.Tool(name="html",inputSchema={"type":"object","properties":{"url":url},"required":["url"]}),
            t.Tool(name="ask",inputSchema={"type":"object"}),
            *[t.Tool(name=name,inputSchema={"type":"object","properties":{"url":url,
                "output_path":{"type":["string","null"],"deprecated":True,"description":"REMOVED in 0.9.0"}},"required":["url"]})
              for name in ("pdf","screenshot")],
            t.Tool(name="execute_js",inputSchema={"type":"object"}),
            t.Tool(name="crawl",inputSchema={"type":"object","properties":{"urls":{"type":"array","items":url},
                "crawler_config":{"type":"object","additionalProperties":True}},"required":["urls"]})]

        async def list_tools(req):
            self.requests.append(req)
            return t.ServerResult(t.ListToolsResult(tools=self.tools))

        async def call_tool(req):
            self.requests.append(req)
            name,args=req.params.name,req.params.arguments or {}
            self.active+=1; self.max_active=max(self.max_active,self.active)
            try:
                await asyncio.sleep(0.05)
            finally:
                self.active-=1
            target_url=args.get("url") or (args.get("urls") or [None])[0]
            if target_url=="https://error.example/":
                payload={"error":403,"detail":"Access denied by fixture"}
            elif name=="md": payload={"url":args["url"],"markdown":self.markdown,"filter":args.get("f")}
            elif name=="html": payload={"html":self.html,"success":True}
            elif name=="crawl":
                rows=[]
                for url_item in args["urls"]:
                    ov=self.crawl_url_overrides.get(url_item,{})
                    err=ov.get("error_message",self.crawl_error)
                    row={"success":err is None,"html":self.html,"error_message":err,
                         "url":url_item,"redirected_url":ov.get("redirected_url",self.redirected_url),
                         "status_code":ov.get("status_code",self.crawl_status_code),
                         "markdown":{"raw_markdown":self.markdown,"fit_markdown":self.fit_markdown if self.fit_markdown is not None else self.markdown}}
                    if "redirected_status_code" in ov or self.redirected_status_code is not None:
                        row["redirected_status_code"]=ov.get("redirected_status_code",self.redirected_status_code)
                    if self.crawl_stats is not None:
                        row["crawl_stats"]=self.crawl_stats
                    rows.append(row)
                payload={"success":True,"results":rows}
            elif name=="pdf": payload={"success":True,"pdf":base64.b64encode(self.pdf).decode()}
            elif name=="screenshot": payload={"success":True,"screenshot":base64.b64encode(PNG).decode()}
            elif name=="ask": payload=json.dumps({"doc_results":[{"text":"Fixture documentation","score":1.0}]})
            else: payload={"error":403,"detail":"disabled"}
            return t.ServerResult(t.CallToolResult(isError=False,content=[t.TextContent(type="text",text=json.dumps(payload))]))
        self.server.request_handlers[t.ListToolsRequest]=list_tools
        self.server.request_handlers[t.CallToolRequest]=call_tool


class AgentFeatureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Debug mode's 100ms callback threshold is too low for the large in-process MCP fixtures on ARM.
        # Keep reporting stalls over 2s; each MCP call also has its own 5s timeout.
        asyncio.get_running_loop().slow_callback_duration=2.0
        self.temp=tempfile.TemporaryDirectory(); self.root=Path(self.temp.name)
        self.auth=self.root/"auth"; self.auth.write_text("Bearer fixture-only-secret"); self.auth.chmod(0o600)
        self.backend=NativeBackend(); self.backend_context=serve(self.backend.app)
        self.backend_port=await self.backend_context.__aenter__()
        self.settings=Settings(auth_file=self.auth,storage_dir=self.root/"content",
            upstream_sse_url=f"http://127.0.0.1:{self.backend_port}/mcp/sse",call_timeout=5)

    async def asyncTearDown(self):
        await self.backend_context.__aexit__(None,None,None); self.temp.cleanup()

    @asynccontextmanager
    async def facade(self):
        sock=socket.socket(); sock.bind(("127.0.0.1",0)); port=sock.getsockname()[1]
        async with serve(create_app(replace(self.settings,port=port)),sock=sock):
            async with httpx.AsyncClient(timeout=10) as client:
                async with streamable_http_client(f"http://127.0.0.1:{port}/mcp",http_client=client) as (r,w,_):
                    async with ClientSession(r,w) as session:
                        await session.initialize(); yield session,port

    async def test_webmux_correlation_id_is_logged_without_document_content_or_url(self):
        correlation_id="0123456789abcdef0123456789abcdef"
        source_url="https://private.example/document?query=PRIVATE_QUERY"
        store=ContentStore(self.root/"correlation-content","https://unused.example")
        document_id=store.put_document("PRIVATE_DOCUMENT_BODY",kind="markdown",source_url=source_url)
        service=AgentService(None,store)
        request=t.CallToolRequest(method="tools/call",params=t.CallToolRequestParams(
            name="read_document",arguments={"document_id":document_id},
            _meta={"webmux.moukaeritai.work/correlation_id":correlation_id},
        ))
        with self.assertLogs("crawl4ai_http.operations",level="INFO") as captured:
            result=await service.call_tool(request)
        self.assertFalse(result.isError)
        joined="\n".join(captured.output)
        self.assertIn(f"correlation_id={correlation_id}",joined)
        self.assertIn("traffic=correlated",joined)
        self.assertNotIn(source_url,joined)
        self.assertNotIn("PRIVATE_QUERY",joined)
        self.assertNotIn("PRIVATE_DOCUMENT_BODY",joined)

    async def test_large_unicode_document_reconstructs_without_refetch(self):
        async with self.facade() as (session,_):
            first=(await session.call_tool("md",{"url":"https://fixture.example/"})).structuredContent
            self.assertEqual(len(first["content"]),10000); self.assertTrue(first["has_more"])
            self.assertEqual(first["total_chars"],len(MARKDOWN))
            before=len(self.backend.requests); pieces=[first["content"]]; offset=first["next_offset"]
            while offset is not None:
                part=(await session.call_tool("read_document",{"document_id":first["document_id"],"offset":offset})).structuredContent
                pieces.append(part["content"]); offset=part["next_offset"]
            self.assertEqual("".join(pieces),MARKDOWN)
            self.assertEqual(len(self.backend.requests),before)

    async def test_outline_and_section_selection_reuse_snapshot(self):
        async with self.facade() as (session,_):
            outline=(await session.call_tool("md",{"url":"https://fixture.example/","mode":"outline"})).structuredContent
            self.assertNotIn("content",outline)
            self.assertEqual([h["title"] for h in outline["headings"]],["Overview","History","Detail","End"])
            before=len(self.backend.requests)
            section=(await session.call_tool("read_document",{"document_id":outline["document_id"],"section_id":"s2"})).structuredContent
            self.assertIn("Retained history",section["content"]); self.assertIn("More context",section["content"])
            self.assertNotIn("Last paragraph",section["content"]); self.assertEqual(len(self.backend.requests),before)

    async def test_pdf_markdown_uses_the_pdf_scraper(self):
        url = "https://fixture.example/notice.pdf"
        async with self.facade() as (session, _):
            result = await session.call_tool("md", {
                "url": url, "filter_type": "raw", "cache_mode": "bypass",
            })
            self.assertFalse(result.isError)
            self.assertIn("Overview", result.structuredContent["content"])
            native = [r for r in self.backend.requests if isinstance(r, t.CallToolRequest)][-1]
            self.assertEqual(native.params.name, "crawl")
            scraping = native.params.arguments["crawler_config"]["params"]["scraping_strategy"]
            self.assertEqual(scraping["type"], "PDFContentScrapingStrategy")

    async def test_pdf_markdown_legacy_cache_revision_uses_pdf_scraper(self):
        url = "https://fixture.example/notice.pdf"
        async with self.facade() as (session, _):
            result = await session.call_tool("md", {
                "url": url, "filter_type": "raw", "cache_revision": "legacy-1",
            })
            self.assertFalse(result.isError)
            native = [r for r in self.backend.requests if isinstance(r, t.CallToolRequest)][-1]
            self.assertEqual(native.params.name, "crawl")
            scraping = native.params.arguments["crawler_config"]["params"]["scraping_strategy"]
            self.assertEqual(scraping["type"], "PDFContentScrapingStrategy")

    async def test_html_mode_rejects_pdf_with_unsupported_media_error(self):
        url = "https://fixture.example/notice.pdf"
        async with self.facade() as (session, _):
            before = sum(isinstance(r, t.CallToolRequest) for r in self.backend.requests)
            result = await session.call_tool("html", {"url": url, "cache_mode": "bypass"})
            self.assertTrue(result.isError)
            self.assertEqual(result.structuredContent["error"]["code"], "unsupported_media_type")
            self.assertIn("use md", result.structuredContent["error"]["message"])
            after = sum(isinstance(r, t.CallToolRequest) for r in self.backend.requests)
            self.assertEqual(after, before)

    async def test_descriptive_schema_legacy_aliases_and_disabled_tools(self):
        async with self.facade() as (session,_):
            catalog={tool.name:tool for tool in (await session.list_tools()).tools}
            self.assertNotIn("execute_js",catalog)
            self.assertEqual(len(catalog),9)
            for name,tool in catalog.items():
                self.assertIs(tool.annotations.readOnlyHint,True,name)
                self.assertIs(tool.annotations.destructiveHint,False,name)
                self.assertIs(tool.annotations.openWorldHint,name not in {"ask","read_document"},name)
                self.assertIn("Read-only",tool.description)
                if name in {"pdf", "screenshot"}:
                    self.assertIn("page cache is not used", tool.description)
                elif name not in {"ask", "read_document"}:
                    self.assertIn("page cache", tool.description)
            md=catalog["md"].inputSchema["properties"]
            self.assertTrue({"filter_type","query","cache_revision"}<=set(md))
            self.assertTrue({"f","q","c"}.isdisjoint(md))
            self.assertNotIn("output_path",catalog["pdf"].inputSchema["properties"])
            await session.call_tool("md",{"url":"https://fixture.example/","f":"raw","c":"revision-2"})
            native=[r for r in self.backend.requests if isinstance(r,t.CallToolRequest)][-1]
            self.assertEqual(native.params.name,"md")
            self.assertEqual(native.params.arguments["f"],"raw"); self.assertEqual(native.params.arguments["c"],"revision-2")
            before=len(self.backend.requests)
            result=await session.call_tool("execute_js",{"url":"https://fixture.example/","scripts":[]})
            self.assertTrue(result.isError); self.assertEqual(len(self.backend.requests),before)
            conflict=await session.call_tool("md",{"url":"https://fixture.example/","f":"fit","filter_type":"raw"})
            self.assertTrue(conflict.isError)
            removed=await session.call_tool("pdf",{"url":"https://fixture.example/","output_path":"/tmp/example.pdf"})
            self.assertTrue(removed.isError)

    async def test_read_only_classification_preserves_other_annotations_and_unknown_tools(self):
        self.settings=replace(self.settings,disabled_tools=())
        self.backend.tools[0].annotations=t.ToolAnnotations(title="Markdown retrieval",idempotentHint=False)
        future=t.Tool(name="future_action",description="An unclassified future operation.",
                      inputSchema={"type":"object"},
                      annotations=t.ToolAnnotations(readOnlyHint=False,title="Future operation"))
        self.backend.tools.append(future)
        async with self.facade() as (session,_):
            catalog={tool.name:tool for tool in (await session.list_tools()).tools}
            self.assertIs(catalog["md"].annotations.readOnlyHint,True)
            self.assertEqual(catalog["md"].annotations.title,"Markdown retrieval")
            self.assertIs(catalog["md"].annotations.idempotentHint,False)
            self.assertIsNone(self.backend.tools[0].annotations.readOnlyHint)
            self.assertIs(catalog["execute_js"].annotations.readOnlyHint,False)
            self.assertIs(catalog["execute_js"].annotations.destructiveHint,True)
            self.assertEqual(catalog["future_action"].model_dump(),future.model_dump())

    async def test_backend_http_error_becomes_semantic_error_and_logs_no_arguments(self):
        async with self.facade() as (session,_):
            with self.assertLogs("crawl4ai_http.operations",level="INFO") as captured:
                result=await session.call_tool("md",{"url":"https://error.example/"})
            self.assertTrue(result.isError); self.assertEqual(result.structuredContent["error"]["code"],"target_access_denied")
            self.assertEqual(result.structuredContent["error"]["status_code"],403)
            self.assertEqual(result.structuredContent["error"]["reason"], "target_access_denied")
            self.assertIn("status=error",captured.output[0]); self.assertIn("error_code=target_access_denied",captured.output[0])
            self.assertIn("reason=target_access_denied", captured.output[0])
            self.assertNotIn("error.example",str(captured.output)); self.assertNotIn("Access denied",str(captured.output))

    async def test_http_404_and_status_failures_are_not_returned_as_success(self):
        self.backend.markdown="# Error 404 - Not Found\n\nPage does not exist."
        async with self.facade() as (session,_):
            for status,reason in [(404,"target_not_found"),(410,"target_gone"),(401,"target_unauthorized"),(429,"target_rate_limited"),(503,"target_server_error")]:
                with self.subTest(status=status):
                    self.backend.crawl_status_code=status
                    with self.assertLogs("crawl4ai_http.operations",level="INFO") as captured:
                        result=await session.call_tool("md",{"url":"https://missing.example/article","f":"fit"})
                    self.assertTrue(result.isError)
                    err=result.structuredContent["error"]
                    self.assertEqual(err["code"],reason)
                    self.assertEqual(err["status_code"],status)
                    self.assertEqual(err["reason"],reason)
                    self.assertNotIn("document_id",result.structuredContent)
                    self.assertIn(f"error_code={reason}",captured.output[0])
                    self.assertIn(f"reason={reason}",captured.output[0])
            self.backend.crawl_status_code=404
            self.backend.crawl_error="Anti-bot challenge"
            short_404=await session.call_tool("md",{"url":"https://missing.example/short-404"})
            self.assertTrue(short_404.isError)
            self.assertEqual(short_404.structuredContent["error"]["code"],"target_not_found")
            self.assertEqual(short_404.structuredContent["error"]["status_code"],404)
            self.backend.crawl_error=None
            self.backend.crawl_status_code=404
            crawl_result=await session.call_tool("crawl",{"urls":["https://missing.example/article"]})
            self.assertTrue(crawl_result.isError)
            self.assertEqual(crawl_result.structuredContent["error"]["code"],"target_not_found")
            self.assertEqual(crawl_result.structuredContent["error"]["status_code"],404)

    async def test_redirect_status_multi_url_crawl_and_unverified_paths(self):
        self.backend.markdown="# Ok\n\nBody."
        async with self.facade() as (session,_):
            self.backend.crawl_status_code=301
            self.backend.redirected_status_code=200
            ok_redirect=await session.call_tool("md",{"url":"https://redirect.example/ok"})
            self.assertFalse(ok_redirect.isError)
            self.assertEqual(ok_redirect.structuredContent["status_code"],200)
            self.assertIs(ok_redirect.structuredContent["http_status_verified"],True)

            self.backend.crawl_status_code=200
            self.backend.redirected_status_code=404
            bad_redirect=await session.call_tool("md",{"url":"https://redirect.example/missing"})
            self.assertTrue(bad_redirect.isError)
            self.assertEqual(bad_redirect.structuredContent["error"]["code"],"target_not_found")
            self.assertEqual(bad_redirect.structuredContent["error"]["status_code"],404)
            self.assertEqual(bad_redirect.structuredContent["error"]["reason"],"target_not_found")

            self.backend.redirected_status_code=None
            self.backend.crawl_status_code=200
            self.backend.crawl_url_overrides={
                "https://ok.example/":{"status_code":200},
                "https://missing.example/":{"status_code":404},
            }
            mixed=await session.call_tool("crawl",{"urls":["https://ok.example/","https://missing.example/"]})
            self.assertFalse(mixed.isError)
            data=mixed.structuredContent
            self.assertTrue(data["partial_failure"])
            self.assertEqual(data["succeeded_count"],1)
            self.assertEqual(data["failed_count"],1)
            self.assertTrue(data["results"][0]["success"])
            self.assertEqual(data["results"][0]["status_code"],200)
            self.assertFalse(data["results"][1]["success"])
            self.assertEqual(data["results"][1]["error"]["code"],"target_not_found")
            self.assertEqual(data["results"][1]["error"]["status_code"],404)
            self.assertEqual(data["results"][1]["error"]["reason"],"target_not_found")

            self.backend.crawl_url_overrides={"https://missing.example/":{"status_code":404},"https://missing2.example/":{"status_code":403}}
            all_failed=await session.call_tool("crawl",{"urls":["https://missing.example/","https://missing2.example/"]})
            self.assertTrue(all_failed.isError)
            self.assertEqual(all_failed.structuredContent["error"]["code"],"target_not_found")
            self.assertEqual(all_failed.structuredContent["error"]["status_code"],404)

            html_res=await session.call_tool("html",{"url":"https://fixture.example/"})
            self.assertFalse(html_res.isError)
            self.assertIsNone(html_res.structuredContent["status_code"])
            self.assertIs(html_res.structuredContent["http_status_verified"],False)
            native=[r for r in self.backend.requests if isinstance(r,t.CallToolRequest)][-1]
            self.assertEqual(native.params.name,"html")

            rev_res=await session.call_tool("md",{"url":"https://fixture.example/","cache_revision":"rev-2"})
            self.assertFalse(rev_res.isError)
            self.assertIsNone(rev_res.structuredContent["status_code"])
            self.assertIs(rev_res.structuredContent["http_status_verified"],False)

    async def test_large_mixed_crawl_preserves_partial_failure_summary_when_bounded(self):
        self.backend.markdown=MARKDOWN
        self.backend.crawl_url_overrides={
            "https://ok.example/":{"status_code":200},
            "https://missing.example/":{"status_code":404},
        }
        async with self.facade() as (session,_):
            mixed=await session.call_tool("crawl",{"urls":["https://ok.example/","https://missing.example/"]})
            self.assertFalse(mixed.isError)
            data=mixed.structuredContent
            self.assertIn("document_id",data)
            self.assertTrue(data["has_more"])
            self.assertTrue(data["partial_failure"])
            self.assertEqual(data["succeeded_count"],1)
            self.assertEqual(data["failed_count"],1)
            content=""; offset=0
            while offset is not None:
                part=(await session.call_tool("read_document",{"document_id":data["document_id"],"offset":offset})).structuredContent
                content+=part["content"]; offset=part["next_offset"]
            reconstructed=json.loads(content)
            self.assertTrue(reconstructed["results"][0]["success"])
            self.assertFalse(reconstructed["results"][1]["success"])
            self.assertEqual(reconstructed["results"][1]["error"]["code"],"target_not_found")
            self.assertEqual(reconstructed["results"][1]["error"]["status_code"],404)

    async def test_blocked_proxy_stats_and_timeout_failures_are_classified(self):
        async with self.facade() as (session,_):
            self.backend.crawl_status_code=200
            self.backend.crawl_stats={"attempts":2,"retries":1,"proxies_used":[
                {"proxy":"p1","status_code":403,"blocked":True,"reason":"Blocked"},
                {"proxy":None,"status_code":200,"blocked":False,"reason":""}]}
            recovered=await session.call_tool("md",{"url":"https://fixture.example/"})
            self.assertFalse(recovered.isError)
            self.assertEqual(recovered.structuredContent["status_code"],200)
            self.backend.crawl_stats={"attempts":1,"retries":0,"proxies_used":[
                {"proxy":None,"status_code":403,"blocked":True,"reason":"Cloudflare challenge detected"}]}
            blocked=await session.call_tool("md",{"url":"https://fixture.example/"})
            self.assertTrue(blocked.isError)
            self.assertEqual(blocked.structuredContent["error"]["reason"],"target_challenge")
            self.backend.crawl_stats=None
            self.backend.crawl_status_code=None
            self.backend.crawl_error="Request timed out after 60s"
            timed_out=await session.call_tool("md",{"url":"https://fixture.example/"})
            self.assertTrue(timed_out.isError)
            self.assertEqual(timed_out.structuredContent["error"]["reason"],"target_timeout")

    async def test_artifact_metadata_download_authorization_and_binary_opt_in(self):
        async with self.facade() as (session,port):
            for name,expected in [("pdf",self.backend.pdf),("screenshot",PNG)]:
                result=await session.call_tool(name,{"url":"https://fixture.example/"})
                self.assertFalse(result.isError)
                value=result.structuredContent
                self.assertNotIn("base64",value); self.assertNotIn(name,value)
                self.assertEqual(value["size_bytes"],len(expected))
                if name=="pdf": self.assertEqual(value["page_count"],1)
                url=urlsplit(value["download_url"])
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
                    response=await client.get(url.path+"?"+url.query)
                    self.assertEqual(response.status_code,200); self.assertEqual(response.content,expected)
                    self.assertIn("attachment",response.headers["content-disposition"])
                    self.assertEqual((await client.get(url.path)).status_code,404)
                    self.assertEqual((await client.get(url.path+"?token=wrong")).status_code,404)
                opt=(await session.call_tool(name,{"url":"https://fixture.example/","include_base64":True})).structuredContent
                self.assertEqual(base64.b64decode(opt["base64"]),expected)
                self.assertEqual(value["artifact_id"],opt["artifact_id"])

    async def test_bm25_retains_neighboring_paragraphs_and_maps_to_raw_fetch(self):
        self.backend.markdown="Before context.\n\nRare astronomy discovery.\n\nAfter context.\n\nUnrelated shopping."
        async with self.facade() as (session,_):
            value=(await session.call_tool("md",{"url":"https://fixture.example/","filter_type":"bm25","query":"astronomy","max_results":1,"context_paragraphs":1})).structuredContent
            self.assertIn("Before context",value["content"]); self.assertIn("After context",value["content"])
            self.assertNotIn("shopping",value["content"])
            self.assertEqual(value["status_code"], 200)
            native=[r for r in self.backend.requests if isinstance(r,t.CallToolRequest)][-1]
            self.assertEqual(native.params.name,"crawl")
            self.assertNotIn("content_filter",native.params.arguments["crawler_config"]["params"]["markdown_generator"]["params"])

    async def test_css_and_json_extraction_are_correct_and_remote_refs_rejected(self):
        async with self.facade() as (session,_):
            value=(await session.call_tool("extract_by_selector",{"url":"https://fixture.example/","css_selector":".product .name","limit":1})).structuredContent
            self.assertEqual(value["items"],["Apple"]); self.assertEqual(value["next_offset"],1)
            schema={"type":"array","x-selector":".product","items":{"type":"object","properties":{
                "name":{"type":"string","x-selector":".name"},"price":{"type":"integer","x-selector":".price"},
                "link":{"type":"string","x-selector":"a","x-attribute":"href"}},"required":["name","price"]}}
            result=await session.call_tool("extract_json",{"url":"https://fixture.example/","json_schema":schema})
            self.assertFalse(result.isError)
            self.assertEqual(result.structuredContent["data"],[{"name":"Apple","price":12,"link":"https://fixture.example/apple"},{"name":"Pear","price":23,"link":"https://fixture.example/pear"}])
            before=len(self.backend.requests)
            result=await session.call_tool("extract_json",{"url":"https://fixture.example/","json_schema":{"$ref":"https://evil.example/schema"}})
            self.assertTrue(result.isError)
            result=await session.call_tool("extract_by_selector",{"url":"https://fixture.example/","css_selector":"[invalid"})
            self.assertTrue(result.isError)
            self.assertEqual(len(self.backend.requests),before)

    async def test_stdio_and_http_share_catalog_and_stored_documents(self):
        async with self.facade() as (http,port):
            value=(await http.call_tool("md",{"url":"https://fixture.example/","chunk_size":25})).structuredContent
            command=StdioServerParameters(command="/usr/bin/python3",args=[str(Path(__file__).resolve().parents[1]/"stdio_http_bridge.py")],env={"CRAWL4AI_HTTP_BRIDGE_URL":f"http://127.0.0.1:{port}/mcp"})
            async with stdio_client(command) as streams:
                async with ClientSession(*streams) as stdio:
                    await stdio.initialize()
                    self.assertEqual((await stdio.list_tools()).model_dump(),(await http.list_tools()).model_dump())
                    more=(await stdio.call_tool("read_document",{"document_id":value["document_id"],"offset":25,"chunk_size":30})).structuredContent
                    self.assertEqual(more["content"],MARKDOWN[25:55])
                    self.assertTrue((await stdio.call_tool("execute_js",{})).isError)
                    results=await asyncio.gather(*[stdio.call_tool("md",{
                        "url":f"https://fixture.example/parallel-{i}","chunk_size":20}) for i in range(2)])
                    self.assertTrue(all(not item.isError for item in results))
                    self.assertGreaterEqual(self.backend.max_active,2)

    async def test_head_is_lightweight_and_get_does_not_open_idle_sse(self):
        async with self.facade() as (_,port):
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
                self.assertEqual((await client.head("/mcp")).status_code,200)
                response=await client.get("/mcp",headers={"Accept":"text/event-stream"})
                self.assertEqual(response.status_code,405)

    async def test_retryability_precondition_failures_and_catalog_caching(self):
        async with self.facade() as (session,_):
            for status,expected_reason,expected_retryable in [
                (406,"target_http_error",False),
                (412,"target_http_error",False),
                (451,"target_http_error",False),
                (429,"target_rate_limited",True),
                (503,"target_server_error",True),
            ]:
                with self.subTest(status=status):
                    self.backend.crawl_status_code=status
                    result=await session.call_tool("md",{"url":"https://status.example/page"})
                    self.assertTrue(result.isError)
                    err=result.structuredContent["error"]
                    self.assertEqual(err["code"],expected_reason)
                    self.assertEqual(err["status_code"],status)
                    self.assertEqual(err["reason"],expected_reason)
                    self.assertIs(err["retryable"],expected_retryable)
                    if expected_retryable:
                        self.assertGreater(err["retry_after_seconds"],0)
                    else:
                        self.assertNotIn("retry_after_seconds",err)

            self.backend.crawl_status_code=None
            self.backend.crawl_error="Blocked by anti-bot protection: Turnstile"
            challenge=await session.call_tool("md",{"url":"https://challenge.example/"})
            self.assertTrue(challenge.isError)
            self.assertEqual(challenge.structuredContent["error"]["reason"],"target_challenge")
            self.assertIs(challenge.structuredContent["error"]["retryable"],False)

            list_requests=[r for r in self.backend.requests if isinstance(r,t.ListToolsRequest)]
            self.assertEqual(len(list_requests),1)


class PersistenceAndDocumentTests(unittest.TestCase):
    def test_store_and_download_links_survive_reopen_without_expiry(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); first=ContentStore(root,"https://fixture.example")
            doc=first.put_document("saved text",kind="markdown")
            artifact=first.put_artifact(b"data",mime_type="application/pdf",filename="page.pdf",metadata={})
            second=ContentStore(root,"https://fixture.example")
            self.assertEqual(second.get_document(doc)["text"],"saved text")
            path,_=second.resolve_artifact(artifact["artifact_id"],first.token(artifact["artifact_id"]))
            self.assertEqual(path.read_bytes(),b"data")
            with self.assertRaises(ValueError): second.resolve_artifact("../.download-key","bad")

    def test_markdown_outline_ignores_code_fences_and_preserves_section_boundaries(self):
        value="# First\n\n```\n## Fake\n```\n\n## Child\n\ntext\n\n# Second\n"
        result=headings(value)
        self.assertEqual([h["title"] for h in result],["First","Child","Second"])
        self.assertEqual(result[0]["end"],result[2]["start"])

    def test_large_structured_response_is_stored_and_reconstructable(self):
        with tempfile.TemporaryDirectory() as directory:
            store=ContentStore(Path(directory),"https://fixture.example")
            original={"records":["😀"*20000]}
            value=AgentService(None,store).bounded(original)
            self.assertTrue(value["has_more"])
            self.assertEqual(json.loads(store.get_document(value["document_id"])["text"]),original)

    def test_bm25_japanese_and_invalid_inputs(self):
        text="松山市の歴史を紹介します。\n\n道後温泉の観光案内です。\n\n近隣の交通情報。"
        result,meta=bm25_context(text,"道後温泉",context_paragraphs=0,max_results=1)
        self.assertIn("道後温泉",result); self.assertNotIn("交通",result)
        with self.assertRaises(ValueError): bm25_context(text,"")
        with self.assertRaises(ValueError): validate_extraction_schema({"$dynamicRef":"https://evil.example"})


if __name__=="__main__": unittest.main()
