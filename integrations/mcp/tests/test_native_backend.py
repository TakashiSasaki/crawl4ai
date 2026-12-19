"""Offline contracts for the in-process Crawl4AI backend.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
import asyncio
import base64
from datetime import datetime
from io import BytesIO
import hashlib
import json
import unittest
import os
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from mcp import types as t
from mcp.shared.exceptions import McpError
from requests import Response, Session

from crawl4ai.agent_mcp import native
from crawl4ai.agent_mcp.pdf_egress import PinnedPDF
from crawl4ai.agent_mcp.agent_tools import AgentService
from crawl4ai.agent_mcp.content_store import ContentStore
from crawl4ai.agent_mcp.tool_errors import UpstreamUnavailable
from crawl4ai import CacheMode, CrawlResult, egress_broker
from crawl4ai.models import CrawlResultContainer
from crawl4ai.processors.pdf.processor import NaivePDFProcessorStrategy


def request(name, **args):
    return t.CallToolRequest(method="tools/call", params=t.CallToolRequestParams(
        name=name, arguments=args))


def pdf_config(**params):
    return {"cache_mode": "bypass", "scraping_strategy": {
        "type": "PDFContentScrapingStrategy", "params": params}}


def pdf_response(content):
    response = Response()
    response.status_code = 200
    response._content = content
    response._content_consumed = True
    return response


class NativeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Preserve asyncio debug checks but avoid false slow-callback notices for local browser fixtures.
        asyncio.get_running_loop().slow_callback_duration = 2.0
        self.settings = SimpleNamespace(max_concurrency=1, call_timeout=10, queue_timeout=1)
        self.backend = native.NativeBackend(self.settings)
        self.policy = self.backend.policy
        self.policy.validate_url = AsyncMock()
        self.addAsyncCleanup(self.backend.close)
        await self.backend.start()

    async def call(self, name, **args):
        result = await self.backend.request(request(name, **args), t.CallToolResult)
        self.assertFalse(result.isError)
        self.assertIsNone(result.structuredContent)
        self.assertEqual(len(result.content), 1)
        return json.loads(result.content[0].text)

    async def test_catalog(self):
        data = Path(native.__file__).parent / "data"
        snapshot = (data / "catalog.json").read_bytes()
        self.assertEqual(hashlib.sha256(snapshot).hexdigest(),
                         "1355362127e14458bf520ca7cf011d3433941f35c858034f667d9d3b235dbf3d")
        req = t.ListToolsRequest(method="tools/list")
        first = await self.backend.request(req, t.ListToolsResult)
        first.tools.clear()
        second = await self.backend.request(req, t.ListToolsResult)
        self.assertEqual(second.model_dump(exclude_none=True, by_alias=True), json.loads(snapshot))

    async def test_other_operations(self):
        for req, response, field in [
            (t.ListResourcesRequest(method="resources/list"), t.ListResourcesResult, "resources"),
            (t.ListResourceTemplatesRequest(method="resources/templates/list"),
             t.ListResourceTemplatesResult, "resourceTemplates"),
        ]:
            self.assertEqual(getattr(await self.backend.request(req, response), field), [])
        with self.assertRaises(McpError) as caught:
            await self.backend.request(t.ListPromptsRequest(method="prompts/list"), t.ListPromptsResult)
        self.assertEqual(caught.exception.error.code, t.METHOD_NOT_FOUND)
        with self.assertRaises(McpError) as caught:
            await self.backend.request(t.ReadResourceRequest(
                method="resources/read", params={"uri": "https://fixture.invalid/"}), t.ReadResourceResult)
        self.assertEqual(caught.exception.error.message, "404: resource not found")

    async def test_ask(self):
        with patch.object(native, "AsyncWebCrawler") as factory:
            result = json.loads(await self.call("ask", query="CrawlerRunConfig",
                                                context_type="all", max_results=3))
            self.assertEqual(len(result["doc_results"]), 3)
            self.assertGreater(result["code_results"][0]["score"], 0)
            self.assertIn("CrawlerRunConfig", result["code_results"][0]["text"])
            for kind in ("doc", "code"):
                full = json.loads(await self.call("ask", context_type=kind))
                source = Path(__file__).resolve().parents[3] / "deploy" / "docker"
                self.assertEqual(full, {kind + "_context": (source / f"c4ai-{kind}-context.md").read_text()})
            factory.assert_not_called()
            self.policy.validate_url.assert_not_awaited()

    async def test_fixed_markdown(self):
        url = "https://fixture.invalid/a%20b"
        row = CrawlResult(url=url, html="<p>fixture</p>", status_code=200, success=True,
                          markdown={"raw_markdown": "raw text", "fit_markdown": "fit text",
                                    "markdown_with_citations": "", "references_markdown": ""})
        with patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as factory:
            crawler = factory.return_value
            crawler.arun.return_value = CrawlResultContainer(row)
            for mode, revision, expected, cache in [
                ("raw", "1", "raw text", CacheMode.ENABLED),
                ("fit", "rev2", "fit text", CacheMode.WRITE_ONLY),
                ("bm25", "0", "fit text", CacheMode.WRITE_ONLY),
            ]:
                self.assertEqual(await self.call("md", url=url, f=mode, c=revision, q="fixture"),
                                 {"success": True, "url": url, "cache": revision, "filter": mode,
                                  "query": "fixture", "markdown": expected})
                self.policy.validate_url.assert_awaited_with("https://fixture.invalid/a b")
                cfg = crawler.arun.await_args.kwargs["config"]
                self.assertEqual(cfg.cache_mode, cache)
                if mode == "bm25":
                    self.assertEqual(cfg.markdown_generator.content_filter.user_query, "fixture")
            self.assertEqual(crawler.close.await_count, 3)

    async def test_disabled_and_invalid(self):
        with patch.object(native, "AsyncWebCrawler") as factory:
            url = "raw:<p>Fixed page</p>"
            for name, args, status in [
                ("execute_js", {"url": url, "scripts": []}, 403),
                ("md", {"url": url, "f": "llm"}, 400),
                ("crawl", {"urls": [url], "hooks": {}}, 403),
                ("crawl", {"urls": [url], "crawler_config": {"js_code": ""}}, 400),
                ("crawl", {"urls": [url], "crawler_configs": [{"actions": []}]}, 400),
                ("pdf", {"url": url}, 400),
                ("screenshot", {"url": url}, 400),
            ]:
                self.assertEqual((await self.call(name, **args))["error"], status)
            factory.assert_not_called()

    def service(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        return AgentService(self.backend, ContentStore(Path(root.name), "https://fixture.invalid"))

    async def test_facade_wait_status_and_bm25(self):
        service = self.service()
        url = "raw:<article><p>River</p></article>"
        row = CrawlResult(url=url, html="<p>River</p>", status_code=200, success=True,
                          cache_status="miss", markdown={"raw_markdown": "River\n\nGinkgo leaves",
                          "fit_markdown": "River", "markdown_with_citations": "", "references_markdown": ""})
        with patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as factory:
            crawler = factory.return_value
            crawler.arun.return_value = CrawlResultContainer(row)
            result = await service.call_tool(request("md", url=url))
            self.assertEqual(result.structuredContent["content"], "River")
            self.assertEqual(crawler.arun.await_args.kwargs["config"].cache_mode, CacheMode.BYPASS)
            result = await service.call_tool(request(
                "md", url=url, f="bm25", q="Ginkgo", c="1", wait_for_selector="article",
                wait_timeout_ms=850, delay_seconds=0.25, context_paragraphs=0))
            data = result.structuredContent
            self.assertEqual(data["content"], "Ginkgo leaves")
            self.assertTrue(data["http_status_verified"])
            self.assertFalse(data["cache_read"])
            cfg = crawler.arun.await_args.kwargs["config"]
            self.assertEqual(cfg.cache_mode, CacheMode.WRITE_ONLY)
            self.assertEqual(cfg.wait_for, "css:article")
            self.assertEqual(cfg.wait_for_timeout, 850)
            self.assertEqual(cfg.delay_before_return_html, 0.25)
            failed = CrawlResult(url=url, html="", success=False, error_message=(
                "Wait condition failed: Timeout after 850ms waiting for selector PRIVATE"))
            crawler.arun.return_value = CrawlResultContainer(failed)
            result = await service.call_tool(request("md", url=url, wait_for_selector="article"))
            self.assertEqual(result.structuredContent["error"]["code"], "wait_timeout")
            self.assertNotIn("PRIVATE", result.content[0].text)
            self.assertEqual(crawler.arun.await_count, 3)

    async def test_partial_failure_refusal_cache_and_configuration_miss(self):
        urls = ["fixture.invalid/ok", "https://fixture.invalid/not-found",
                "https://fixture.invalid/skip", "https://fixture.invalid/refused"]

        async def validate(url):
            if url.endswith("refused"):
                raise ValueError("PRIVATE")

        async def run(url, config, **kwargs):
            return CrawlResultContainer(CrawlResult(
                url=url, success=True, html="<p>Fixed content</p>", cache_status="miss",
                status_code=404 if url.endswith("not-found") else 200))

        self.policy.validate_url.side_effect = validate
        service = self.service()
        with patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as factory:
            crawler = factory.return_value
            # Exercise the SDK dispatcher's real per-URL matching and result wrappers.
            from crawl4ai import AsyncWebCrawler
            crawler.arun_many = AsyncWebCrawler.arun_many.__get__(crawler)
            crawler.arun.side_effect = run
            result = await service.call_tool(request("crawl", urls=urls,
                crawler_configs=[{"url_matcher": ["*/ok", "*/not-found"]}]))
            data = result.structuredContent
            self.assertEqual(data["failed_count"], 3)
            self.assertEqual(data["succeeded_count"], 1)
            self.assertTrue(data["partial_failure"])
            refused, ok, missing, skipped = data["results"]
            self.assertFalse(refused["success"])
            self.assertEqual(ok["url"], "https://fixture.invalid/ok")
            self.assertEqual(ok["cache_status"], "miss")
            self.assertEqual(missing["error"]["reason"], "target_not_found")
            self.assertEqual(skipped["metadata"]["status"], "no_config_match")
            self.assertNotIn("PRIVATE", result.content[0].text)
            self.assertEqual(crawler.arun.await_count, 2)
            self.assertEqual(self.policy.validate_url.await_count, 4)
            crawler.close.assert_awaited_once()
            self.assertEqual((await self.call("crawl", urls=urls[-1:]))["error"], 400)
            factory.assert_called_once()

    async def test_html_and_artifacts(self):
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=60, height=60)
        buf = BytesIO()
        writer.write(buf)
        pdf = buf.getvalue()
        png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
               "/x8AAwMCAO+jRZkAAAAASUVORK5CYII=")
        url = "https://fixture.invalid/article"
        service = self.service()
        row = CrawlResult(url=url, html="<body><style>hidden</style><p>River</p></body>",
                          success=True, status_code=200, pdf=pdf, screenshot=png)
        with patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as factory:
            crawler = factory.return_value
            crawler.arun.return_value = CrawlResultContainer(row)
            result = await service.call_tool(request("html", url=url))
            self.assertTrue(result.structuredContent["http_status_verified"])
            self.assertEqual(result.structuredContent["status_code"], 200)
            self.assertIn("River", result.structuredContent["content"])
            self.assertNotIn("hidden", result.structuredContent["content"])
            for tool, binary, key in (("pdf", pdf, "page_count"),
                                      ("screenshot", base64.b64decode(png), "width")):
                result = await service.call_tool(request(tool, url=url))
                data = result.structuredContent
                self.assertEqual(data[key], 1)
                self.assertNotIn("base64", data)
                self.assertEqual(data["sha256"], hashlib.sha256(binary).hexdigest())
                cfg = crawler.arun.await_args.kwargs["config"]
                self.assertTrue(getattr(cfg, tool))
                if tool == "screenshot":
                    self.assertEqual(cfg.screenshot_wait_for, 2)
            self.assertEqual(crawler.arun.await_count, 3)

    async def test_pdf_crawl_metadata_and_pairing(self):
        from crawl4ai.processors.pdf import PDFCrawlerStrategy
        url = "https://fixture.invalid/article.pdf"
        with patch.object(native, "_PDFWebCrawler", return_value=AsyncMock()) as factory:
            result = await self.call("crawl", urls=[url], crawler_configs=[pdf_config(), {}])
            self.assertEqual(result["error"], 400)
            factory.assert_not_called()
            factory.return_value.arun.return_value = CrawlResultContainer(CrawlResult(
                url=url, html="", success=True, pdf=b"%PDF-\xff",
                metadata={"date": datetime(2026, 1, 1)}))
            result = await self.call("crawl", urls=[url], crawler_config=pdf_config())
            self.assertIsInstance(factory.call_args.kwargs["crawler_strategy"], PDFCrawlerStrategy)
            row = result["results"][0]
            self.assertEqual(row["metadata"]["date"], "2026-01-01T00:00:00")
            self.assertEqual(base64.b64decode(row["pdf"]), b"%PDF-\xff")

    async def test_single_pdf_url_uses_pdf_crawler_without_manual_strategy(self):
        from crawl4ai.processors.pdf import PDFCrawlerStrategy
        url = "https://fixture.invalid/notice.pdf"
        row = CrawlResult(url=url, html="<div>PDF content</div>", success=True,
                          status_code=200, cleaned_html="<div>PDF content</div>")
        with patch.object(native, "_PDFWebCrawler", return_value=AsyncMock()) as pdf_factory, \
                patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as browser_factory:
            pdf_factory.return_value.arun.return_value = CrawlResultContainer(row)
            browser_factory.return_value.arun.return_value = CrawlResultContainer(row)
            result = await self.call("crawl", urls=[url], crawler_config={
                "scraping_strategy": {"type": "LXMLWebScrapingStrategy", "params": {}}
            })
        self.assertEqual(result["results"][0]["success"], True)
        pdf_factory.assert_called_once()
        browser_factory.assert_not_called()
        self.assertIsInstance(pdf_factory.call_args.kwargs["crawler_strategy"], PDFCrawlerStrategy)
        self.assertIsInstance(pdf_factory.return_value.arun.await_args.kwargs["config"].scraping_strategy, PinnedPDF)

    async def test_pdf_download_and_parser_leave_loop_free(self):
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=60, height=60)
        buf = BytesIO()
        writer.write(buf)
        loop = asyncio.get_running_loop()
        entered, release = asyncio.Event(), threading.Event()
        threads = []
        parse = NaivePDFProcessorStrategy.process_batch

        def download(*args, **kwargs):
            threads.append(threading.get_ident())
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(3):
                raise RuntimeError("Loop stalled")
            return pdf_response(buf.getvalue())

        def process(*args, **kwargs):
            threads.append(threading.get_ident())
            return parse(*args, **kwargs)

        with patch.object(egress_broker, "resolve_and_pin"), \
                patch.object(PinnedPDF, "_peer_ip", return_value="93.184.216.34"), \
                patch.object(Session, "get", side_effect=download) as get, \
                patch.object(NaivePDFProcessorStrategy, "process_batch", process):
            task = asyncio.create_task(self.call("crawl", urls=["https://fixture.invalid/doc.pdf"],
                                                 crawler_config=pdf_config(max_pdf_seconds=2)))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertFalse(task.done())
                self.assertNotEqual(threads[0], threading.get_ident())
            finally:
                release.set()
            row = (await task)["results"][0]
            self.assertTrue(row["success"], row.get("error_message"))
            self.assertEqual(row["metadata"]["pages"], 1)
            self.assertIn("pdf-page", row["cleaned_html"])
            self.assertEqual(threads, [threads[0]] * 2)
            get.assert_called_once()
            self.assertLessEqual(get.call_args.kwargs["timeout"].total, 2)

    async def test_pdf_batch_uses_remaining_call_budget_and_cleans_up(self):
        self.settings.call_timeout = 0.5
        paths = []

        async def validate(url):
            await asyncio.sleep(0.05)

        def stalled_parse(processor, path, check):
            paths.append(path)
            end = time.monotonic() + 2
            while time.monotonic() < end:
                check()
                time.sleep(0.005)
            raise RuntimeError("PDF budget was ignored")

        self.policy.validate_url.side_effect = validate
        with patch.object(egress_broker, "resolve_and_pin"), \
                patch.object(PinnedPDF, "_peer_ip", return_value="93.184.216.34"), \
                patch.object(Session, "get", return_value=pdf_response(b"%PDF")) as get, \
                patch.object(NaivePDFProcessorStrategy, "process_batch", stalled_parse):
            started = time.monotonic()
            with self.assertRaises(UpstreamUnavailable) as caught:
                await self.call("crawl", urls=["https://fixture.invalid/doc.pdf"],
                                crawler_configs=[pdf_config()])
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(caught.exception.details["reason"], "backend_timeout")
        get.assert_called_once()
        budget = get.call_args.kwargs["timeout"]
        self.assertLess(budget.connect_timeout, 0.46)
        self.assertLess(budget.read_timeout, 0.46)
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].exists())
        await self.test_catalog()

    async def test_pdf_target_timeout_is_a_redacted_failure_row(self):
        with patch.object(PinnedPDF, "scrap", side_effect=TimeoutError(
                "Timeout /home/PRIVATE/file.pdf?token=SECRET")):
            result = await self.call("crawl", urls=["https://fixture.invalid/doc.pdf"],
                                     crawler_config=pdf_config())
        row = result["results"][0]
        self.assertFalse(row["success"])
        self.assertEqual(row["error_message"], "Target timeout")
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertNotIn("/home/", json.dumps(result))

    async def test_pdf_cancel_and_cancelled_close_drain_worker_before_policy(self):
        loop = asyncio.get_running_loop()
        entered, draining, release = asyncio.Event(), asyncio.Event(), threading.Event()
        wait_idle = self.backend._idle.wait

        async def waiting():
            draining.set()
            await wait_idle()

        def blocked(*args, **kwargs):
            loop.call_soon_threadsafe(entered.set)
            release.wait(3)
            raise RuntimeError("PRIVATE")

        self.settings.queue_timeout = 0.02
        with patch.object(PinnedPDF, "scrap", side_effect=blocked) as scrap, \
                patch.object(self.backend._idle, "wait", side_effect=waiting), \
                patch.object(self.policy, "close", wraps=self.policy.close) as stop, \
                patch.object(native.async_db_manager, "cleanup") as cleanup:
            task = asyncio.create_task(self.call("crawl", crawler_config=pdf_config(),
                urls=["https://one.invalid/a.pdf", "https://two.invalid/b.pdf"]))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                with self.assertRaises(UpstreamUnavailable) as busy:
                    await self.backend.request(t.ListToolsRequest(method="tools/list"), t.ListToolsResult)
                self.assertEqual(busy.exception.details["reason"], "queue_timeout")
                shutdown = asyncio.create_task(self.backend.close())
                await asyncio.wait_for(draining.wait(), 2)
                shutdown.cancel()
                await asyncio.sleep(0)
                shutdown.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                self.assertFalse(shutdown.done())
                self.assertTrue(self.backend._pages.locked())
                self.policy._require_active()
                cleanup.assert_not_awaited()
                stop.assert_not_awaited()
            finally:
                release.set()
            for pending in (task, shutdown):
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(pending, 2)
            scrap.assert_called_once()
            cleanup.assert_awaited_once()
            stop.assert_awaited_once()
            self.assertIsNone(egress_broker.get_egress_proxy())
            await self.backend.start()
            await self.test_catalog()

    async def test_queue_timeout_no_replay_and_recovery(self):
        entered = asyncio.Event()

        async def blocked(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        with patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as factory:
            crawler = factory.return_value
            crawler.arun.side_effect = blocked
            self.settings.queue_timeout = 0.02
            self.settings.call_timeout = 0.5
            first = asyncio.create_task(self.call("html", url="raw:<p>River</p>"))
            await asyncio.wait_for(entered.wait(), 2)
            with self.assertRaises(UpstreamUnavailable) as busy:
                await self.call("html", url="raw:<p>Leaf</p>")
            self.assertEqual(busy.exception.details["reason"], "queue_timeout")
            with self.assertRaises(UpstreamUnavailable) as timeout:
                await first
            self.assertEqual(timeout.exception.details["reason"], "backend_timeout")
            crawler.arun.assert_awaited_once()
            crawler.close.assert_awaited_once()
            await self.test_catalog()

    async def test_start_failure_and_shutdown(self):
        await self.backend.close()
        with patch.object(self.policy, "start", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                await self.backend.start()
        with self.assertRaises(UpstreamUnavailable):
            await self.call("html", url="raw:<p>River</p>")
        await self.backend.start()
        with patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as factory:
            crawler = factory.return_value
            crawler.start.side_effect = RuntimeError("PRIVATE")
            with self.assertRaises(UpstreamUnavailable) as caught:
                await self.call("html", url="raw:<p>River</p>")
            self.assertNotIn("PRIVATE", str(caught.exception))
            crawler.close.assert_awaited_once()
            crawler.arun.assert_not_awaited()

    async def test_shutdown_drains_cancelled_operation_before_policy_close(self):
        entered, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def blocked(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        async def close():
            closing.set()
            await release.wait()

        with patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as factory, \
                patch.object(self.policy, "close", wraps=self.policy.close) as stop:
            crawler = factory.return_value
            crawler.arun.side_effect = blocked
            crawler.close.side_effect = close
            task = asyncio.create_task(self.call("html", url="raw:<p>River</p>"))
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            await asyncio.wait_for(closing.wait(), 2)
            shutdown = asyncio.create_task(self.backend.close())
            await asyncio.sleep(0)
            try:
                self.assertFalse(shutdown.done())
                stop.assert_not_awaited()
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(shutdown, 2)
            stop.assert_awaited_once()
            crawler.close.assert_awaited_once()

    @unittest.skipUnless(os.getenv("CRAWL4AI_NATIVE_BROWSER_TEST") == "1",
                         "requires an isolated SDK cache and installed Chromium")
    async def test_sdk_rendered_fixture(self):
        from pypdf import PdfReader
        self.settings.call_timeout = 30
        self.policy.validate_url = native.NativePolicy.validate_url.__get__(self.policy)
        article = "<article><p>" + ("A quiet river flows down the valley. " * 32) + "Ginkgo</p></article>"
        url = ("raw:<html><body><div id='story'></div><script>setTimeout(() => {"
               "document.querySelector('#story').innerHTML = " + json.dumps(article)
               + ";}, 100)</script></body></html>")
        service = self.service()
        result = await service.call_tool(request(
            "md", url=url, wait_for_selector="article", filter_type="bm25", query="Ginkgo"))
        self.assertFalse(result.isError)
        self.assertIn("Ginkgo", result.structuredContent["content"])
        result = await service.call_tool(request(
            "md", url=url, wait_for_selector="#absent", wait_timeout_ms=100))
        self.assertEqual(result.structuredContent["error"]["code"], "wait_timeout")
        data = await self.call("crawl", urls=["raw:" + article],
                               crawler_config={"screenshot": True, "pdf": True})
        row = data["results"][0]
        self.assertTrue(row["success"])
        self.assertEqual(row["cache_status"], "miss")
        self.assertTrue(base64.b64decode(row["screenshot"]).startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(PdfReader(BytesIO(base64.b64decode(row["pdf"]))).pages), 0)

    async def test_facade_catalog_ask_and_llm_error(self):
        service = self.service()
        catalog = await service.list_tools(t.ListToolsRequest(method="tools/list"))
        self.assertEqual({tool.name for tool in catalog.tools}, {
            "md", "crawl", "ask", "html", "pdf", "screenshot", "extract_json",
            "extract_by_selector", "read_document",
        })
        with patch.object(native, "AsyncWebCrawler") as factory:
            result = await service.call_tool(request("ask", query="CrawlerRunConfig", max_results=1))
            self.assertEqual(len(json.loads(result.structuredContent["content"])["doc_results"]), 1)
            result = await service.call_tool(request("execute_js", url="raw:<p>Garden</p>", scripts=[]))
            self.assertEqual(result.structuredContent["error"]["code"], "tool_disabled")
            result = await service.call_tool(request("md", url="raw:<p>Garden</p>", f="llm"))
            self.assertEqual(result.structuredContent["error"]["code"], "target_http_error")
            self.assertEqual(result.structuredContent["error"]["status_code"], 400)
            factory.assert_not_called()

    async def test_cache_hit_skips_browser_startup(self):
        from crawl4ai.models import MarkdownGenerationResult
        service = self.service()
        cached = CrawlResult(
            url="https://fixture.example/",
            html="<html><body><h1>Cached</h1><p>Body</p></body></html>",
            cleaned_html="<h1>Cached</h1><p>Body</p>",
            markdown=MarkdownGenerationResult(
                raw_markdown="# Cached\n\nBody",
                markdown_with_citations="",
                references_markdown="",
                fit_markdown="# Cached\n\nBody",
            ),
            success=True,
            cached_at=1700000000.0,
        )
        with patch.object(native.async_db_manager, "aget_cached_url", AsyncMock(return_value=cached)), \
                patch.object(native, "AsyncWebCrawler") as factory:
            result = await service.call_tool(request(
                "md", url="https://fixture.example/", filter_type="raw", cache_mode="enabled",
            ))
            self.assertFalse(result.isError)
            self.assertEqual(result.structuredContent["cache_status"], "hit")
            self.assertEqual(result.structuredContent["cache_mode"], "enabled")
            self.assertIn("Cached", result.structuredContent["content"])
            factory.assert_not_called()

    async def test_cancel_during_cleanup(self):
        closing, release = asyncio.Event(), asyncio.Event()

        async def close():
            closing.set()
            await release.wait()

        with patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as factory:
            crawler = factory.return_value
            crawler.arun.return_value = CrawlResultContainer(CrawlResult(
                url="raw:<p>River</p>", success=True, html="<p>River</p>"))
            crawler.close.side_effect = close
            task = asyncio.create_task(self.call("html", url="raw:<p>River</p>"))
            await asyncio.wait_for(closing.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            try:
                self.assertFalse(task.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            crawler.close.assert_awaited_once()

    async def test_outline_lead_excerpt_link_safe_chunk_and_compact_crawl(self):
        from crawl4ai.agent_mcp.documents import document_view, extract_lead_excerpt
        from crawl4ai.models import MarkdownGenerationResult
        service = self.service()
        long_md = (
            "# Main Title\n\nOpening summary paragraph.\n\n"
            + ("filler text " * 60)
            + "\n\n## [Access Ranking](https://example.invalid/ranking/very-long-path-that-would-cut)"
        )
        doc_id = service.store.put_document(long_md, kind="markdown", source_url="https://example.invalid/")
        outline = document_view(service.store, doc_id, mode="outline")
        self.assertIn("lead_excerpt", outline)
        self.assertIn("Opening summary paragraph.", outline["lead_excerpt"])
        self.assertNotIn("[Access Ranking](", outline["lead_excerpt"])
        self.assertFalse(outline["lead_excerpt"].rstrip(".").endswith("##"))

        # Content chunking should not split inside a Markdown link and next_offset should resume at '['.
        chunk_md = "Intro text. [Click Here](https://example.invalid/very/long/target/url) trailing."
        chunk_id = service.store.put_document(chunk_md, kind="markdown", source_url="https://example.invalid/c")
        part1 = document_view(service.store, chunk_id, offset=0, chunk_size=35, mode="content")
        self.assertTrue(part1["has_more"])
        self.assertEqual(part1["content"], "Intro text. ")
        self.assertEqual(part1["next_offset"], len("Intro text. "))
        part2 = document_view(service.store, chunk_id, offset=part1["next_offset"], chunk_size=100, mode="content")
        self.assertFalse(part2["has_more"])
        self.assertEqual(part2["content"], "[Click Here](https://example.invalid/very/long/target/url) trailing.")

        # Test extract_lead_excerpt directly with pre-truncated text
        self.assertNotIn("[Access", extract_lead_excerpt("Summary.\n\n## [Access](https://example.com/a", 200))

        # Test crawl output_format='markdown' omits raw HTML and returns document_id + compact markdown.
        row_ok = CrawlResult(
            url="https://fixture.invalid/ok",
            html="<html><body><h1>Hello</h1><p>World</p></body></html>",
            cleaned_html="<h1>Hello</h1><p>World</p>",
            markdown=MarkdownGenerationResult(raw_markdown="# Hello\n\nWorld", fit_markdown="# Hello\n\nWorld", markdown_with_citations="", references_markdown=""),
            success=True,
            status_code=200,
        )
        row_fail = CrawlResult(
            url="https://fixture.invalid/missing",
            html="",
            success=False,
            status_code=404,
            error_message="HTTP 404",
        )
        with patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as factory:
            crawler = factory.return_value
            crawler.arun_many.return_value = [row_ok, row_fail]
            result = await service.call_tool(request(
                "crawl",
                urls=["https://fixture.invalid/ok", "https://fixture.invalid/missing"],
                output_format="markdown",
                filter_type="fit",
            ))
            self.assertFalse(result.isError)
            data = result.structuredContent
            self.assertEqual(data["output_format"], "markdown")
            self.assertEqual(len(data["results"]), 2)
            ok_item, fail_item = data["results"]
            self.assertTrue(ok_item["success"])
            self.assertIn("document_id", ok_item)
            self.assertIn("World", ok_item["markdown"])
            self.assertNotIn("html", ok_item)
            self.assertNotIn("cleaned_html", ok_item)
            self.assertFalse(fail_item["success"])
            self.assertEqual(fail_item["status_code"], 404)
            self.assertIn("error", fail_item)

    async def test_round2_chunk_list_rewind_and_extractors(self):
        from crawl4ai.agent_mcp.documents import document_view
        service = self.service()
        # List prefix before a long link should rewind to the newline before '  * '.
        list_md = "Intro line.\n  * [Very Long Link Label](https://example.invalid/very/long/url/path)"
        lid = service.store.put_document(list_md, kind="markdown", source_url="https://example.invalid/list")
        p1 = document_view(service.store, lid, offset=0, chunk_size=30, mode="content")
        self.assertEqual(p1["content"], "Intro line.\n")
        p2 = document_view(service.store, lid, offset=p1["next_offset"], chunk_size=200, mode="content")
        self.assertEqual(p2["content"], "  * [Very Long Link Label](https://example.invalid/very/long/url/path)")

        html_doc = (
            "<html><body><nav><a href='/nav'>Nav</a></nav>"
            "<main><a href='/empty'><img src='x.png'/></a><a href='/ok'>Article</a></main>"
            "</body></html>"
        )
        row = CrawlResult(url="https://fixture.invalid/page", html=html_doc, success=True, status_code=200)
        with patch.object(native, "AsyncWebCrawler", return_value=AsyncMock()) as factory:
            factory.return_value.arun.return_value = CrawlResultContainer(row)
            sel_res = await service.call_tool(request(
                "extract_by_selector",
                url="https://fixture.invalid/page",
                css_selector="a[href]",
                scope="main",
                skip_empty=True,
                attributes=["text", "href"],
            ))
            self.assertFalse(sel_res.isError)
            items = sel_res.structuredContent["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["text"], "Article")
            self.assertEqual(items[0]["href"], "https://fixture.invalid/ok")

            json_res = await service.call_tool(request(
                "extract_json",
                url="https://fixture.invalid/page",
                base_selector="main",
                skip_empty_items=True,
                json_schema={
                    "type": "array",
                    "x-selector": "a",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "href": {"type": "string", "x-attribute": "href"},
                        },
                        "required": ["title", "href"],
                    },
                },
            ))
            self.assertFalse(json_res.isError)
            self.assertEqual(len(json_res.structuredContent["data"]), 1)
            self.assertEqual(json_res.structuredContent["data"][0]["href"], "https://fixture.invalid/ok")
