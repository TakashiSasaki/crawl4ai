"""Offline contracts for native MCP outbound policy. No sockets or browsers.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
import asyncio
from contextlib import ExitStack
import importlib
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

import requests

from crawl4ai import CacheMode, egress_broker as broker, egress_policy, egress_proxy
from crawl4ai.agent_mcp.native_policy import NativePolicy
from crawl4ai.agent_mcp.pdf_egress import _PinnedRequests
from crawl4ai.async_crawler_strategy import AsyncPlaywrightCrawlerStrategy, UndetectedAdapter
from crawl4ai.async_url_seeder import AsyncUrlSeeder
from crawl4ai.cache_validator import CacheValidator
from crawl4ai.processors import pdf
from crawl4ai.utils import RobotsParser

PROXY = "http://127.0.0.1:23456"
PUBLIC = "93.184.216.34"


def answers(*ips):
    return [(2, 1, 6, "", (ip, 443)) for ip in ips]


def writer_stub():
    writer = Mock(drain=AsyncMock())
    writer.is_closing.return_value = False
    return writer


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Mock(wait_closed=AsyncMock())
        sock = Mock()
        sock.getsockname.return_value = ("127.0.0.1", 23456)
        self.server.sockets = [sock]
        patches = ExitStack()
        self.addCleanup(patches.close)
        self.listen = patches.enter_context(patch("asyncio.start_server", return_value=self.server))
        self.resolve = patches.enter_context(patch.object(broker, "_resolve", return_value=answers(PUBLIC)))
        self.dial = patches.enter_context(patch("asyncio.open_connection", new_callable=AsyncMock))
        self.policy = NativePolicy()
        self.addAsyncCleanup(self.policy.close)
        await self.policy.start()

    async def test_process_ownership_and_restart(self):
        await self.policy.start()
        self.listen.assert_awaited_once()
        self.assertEqual(self.listen.await_args.args[1:], ("127.0.0.1", 0))
        other = NativePolicy()
        with self.assertRaises(RuntimeError):
            await other.start()
        await other.close()
        self.assertEqual(broker.get_egress_proxy(), PROXY)
        self.assertEqual(egress_policy.proxy_url(), PROXY)
        await self.policy.close()
        await self.policy.close()
        self.server.close.assert_called_once()
        self.server.wait_closed.assert_awaited_once()
        self.assertIsNone(broker.get_egress_proxy())
        self.assertIsNone(egress_policy.proxy_url())
        self.assertIsNone(pdf._url_validator)
        self.assertIsNone(pdf._peer_ip_validator)
        for build in (self.policy.run_config, self.policy.browser_config):
            with self.assertRaises(RuntimeError):
                build(None)
        with self.assertRaises(RuntimeError):
            await self.policy.validate_url("raw:<p>Inline</p>")
        await self.policy.start()

    async def test_start_failure_rolls_back_all_hooks(self):
        await self.policy.close()
        with patch.object(broker, "enforce_egress", side_effect=broker.EgressBlocked):
            with self.assertRaises(broker.EgressBlocked):
                await self.policy.start()
        self.assertEqual(self.server.close.call_count, 2)
        self.assertIsNone(broker.get_egress_proxy())
        self.assertIsNone(egress_policy.proxy_url())
        self.assertIsNone(pdf._url_validator)
        self.assertIsNone(pdf._peer_ip_validator)
        for flag in ("ALLOW_INTERNAL", "ALLOW_INSECURE_TLS"):
            with patch.object(broker, flag, True), self.assertRaises(RuntimeError):
                await self.policy.start()
        await self.policy.start()

    async def test_stop_drains_pending_client(self):
        handler = self.listen.await_args.args[0]
        writer = writer_stub()
        client = asyncio.create_task(handler(asyncio.StreamReader(), writer))
        await asyncio.sleep(0)
        await self.policy.close()
        self.assertTrue(client.done())
        writer.close.assert_called_once()

    async def test_cancelled_start_and_existing_policy(self):
        await self.policy.close()
        with patch.object(egress_policy, "proxy_url", return_value=PROXY):
            with self.assertRaises(RuntimeError):
                await self.policy.start()
        self.listen.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.policy.start()
        self.assertIsNone(egress_policy.proxy_url())
        self.listen.side_effect = None
        await self.policy.start()
        with patch.object(egress_policy, "proxy_url", return_value=None):
            with self.assertRaises(RuntimeError):
                self.policy.browser_config(None)

    async def test_seed_validation(self):
        for url in ("raw:<p>Inline</p>", "raw://<p>Inline</p>"):
            await self.policy.validate_url(url)
        for url in ("file:///document", "data:text/plain,hello", "https://", "https://localhost/",
                    "http://example.test:0/", "http://user@example.test/", "https://example.test:bad/"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "^URL blocked$"):
                await self.policy.validate_url(url)
        self.resolve.assert_not_called()
        await self.policy.validate_url("https://docs.example/page")
        self.resolve.assert_called_once_with("docs.example", 443)
        for blocked in ("127.0.0.1", "10.0.0.1", "169.254.1.1", "224.0.0.1", "::1",
                        "::ffff:127.0.0.1", "64:ff9b::a00:1", "2002:a00:1::", "ff02::1"):
            self.resolve.return_value = answers(PUBLIC, blocked)
            with self.subTest(ip=blocked), self.assertRaisesRegex(ValueError, "^URL blocked$"):
                await self.policy.validate_url("https://docs.example/page")

    async def test_browser_launch_and_context_both_adapters(self):
        for adapter in (None, UndetectedAdapter()):
            cfg = self.policy.browser_config({"type": "BrowserConfig", "params": {
                "viewport": {"width": 6000, "height": 700}, "enable_stealth": adapter is not None,
            }})
            self.assertEqual(cfg.viewport_width, 4000)
            manager = AsyncPlaywrightCrawlerStrategy(
                browser_config=cfg, browser_adapter=adapter
            ).browser_manager
            self.assertEqual(manager.use_undetected, adapter is not None)
            launch = manager._build_browser_args()
            self.assertEqual(launch["proxy"]["server"], PROXY)
            self.assertIn("--proxy-bypass-list=<-loopback>", launch["args"])
            self.assertIn("--disable-quic", launch["args"])
            self.assertFalse(any(a.startswith("--ignore-certificate") for a in launch["args"]))
            manager.browser = AsyncMock()
            await manager.create_browser_context(self.policy.run_config(None))
            context = manager.browser.new_context.await_args.kwargs
            self.assertIs(context["ignore_https_errors"], False)
            self.assertIsNone(context["proxy"])  # inherit pinned launch proxy

    async def test_serialized_nested_extraction_schema_round_trip(self):
        from crawl4ai.async_configs import to_serializable_dict
        from crawl4ai.extraction_strategy import JsonCssExtractionStrategy

        schema = {"name": "Headings", "baseSelector": "article",
                  "fields": [{"name": "title", "selector": "h1", "type": "text"}]}
        strategy = JsonCssExtractionStrategy(schema)
        config = self.policy.run_config({"extraction_strategy": to_serializable_dict(strategy)})
        self.assertEqual(config.extraction_strategy.schema, schema)

    async def test_sdk_helper_proxy(self):
        validator = CacheValidator()
        self.addAsyncCleanup(validator.close)
        with patch("httpx.AsyncClient", return_value=AsyncMock()) as factory:
            await validator._get_client()
        self.assertEqual(factory.call_args.kwargs["proxy"], PROXY)
        self.assertTrue(factory.call_args.kwargs["follow_redirects"])
        with patch("pathlib.Path.mkdir"), patch("httpx.AsyncClient") as create:
            AsyncUrlSeeder()
            self.assertEqual(create.call_args.kwargs["proxy"], PROXY)
        robots = Mock()
        robots._get_cached_rules.return_value = (None, False)
        with patch("aiohttp.ClientSession") as session:
            get = session.return_value.__aenter__.return_value.get = Mock(side_effect=OSError)
            await RobotsParser.can_fetch(robots, "https://docs.example/path")
            get.assert_called_once_with("https://docs.example/robots.txt", proxy=PROXY)

    async def test_proxy_checks_new_hops_before_dial(self):
        handler = self.listen.await_args.args[0]
        await self.policy.validate_url("https://docs.example/start")
        self.resolve.return_value = answers("10.0.0.1")
        for request in (b"GET http://other.example/next HTTP/1.1", b"CONNECT other.example:443 HTTP/1.1"):
            reader = asyncio.StreamReader()
            reader.feed_data(request + b"\r\n\r\n")
            reader.feed_eof()
            client = writer_stub()
            await handler(reader, client)
            self.assertIn(b"403 Forbidden", client.write.call_args.args[0])
        self.dial.assert_not_awaited()

    async def test_proxy_http_and_connect_use_numeric_destination(self):
        handler = self.listen.await_args.args[0]
        for request in (b"GET http://docs.example/path HTTP/1.1", b"CONNECT docs.example:443 HTTP/1.1"):
            client = asyncio.StreamReader()
            client.feed_data(request + b"\r\nHost: docs.example\r\nProxy-Authorization: stub\r\n\r\n")
            client.feed_eof()
            upstream = asyncio.StreamReader()
            upstream.feed_eof()
            writer = writer_stub()
            self.dial.return_value = upstream, writer
            with patch.object(egress_proxy, "_use_upstream", side_effect=AssertionError):
                await handler(client, writer_stub())
            self.dial.assert_awaited_with(PUBLIC, 443 if request.startswith(b"CONNECT") else 80)
            if request.startswith(b"GET"):
                data = writer.write.call_args.args[0]
                self.assertIn(b"Host: docs.example\r\n", data)
                self.assertNotIn(b"Proxy-Authorization", data)
                self.assertIn(b"Connection: close", data)
        self.assertEqual(self.resolve.call_count, 2)

    async def test_wait_and_markdown_contract(self):
        params = {"wait_for": ".ready", "wait_for_timeout": 3000,
                  "cache_mode": {"type": "CacheMode", "params": "write_only"},
                  "markdown_generator": {"type": "DefaultMarkdownGenerator", "params": {
                      "content_filter": {"type": "PruningContentFilterLXML", "params": {}}}},
                  "scraping_strategy": {"type": "LXMLWebScrapingStrategy", "params": {}}}
        cfg = self.policy.run_config({"type": "CrawlerRunConfig", "params": params})
        self.assertEqual(cfg.wait_for, "css:.ready")
        self.assertEqual(cfg.wait_for_timeout, 3000)
        self.assertIs(cfg.cache_mode, CacheMode.WRITE_ONLY)
        self.assertIsNone(cfg.js_code)
        self.assertEqual(params["wait_for"], ".ready")
        strategy = AsyncPlaywrightCrawlerStrategy(browser_config=self.policy.browser_config(None))
        raw = "raw:<p class='ready'>Rendered</p>"
        with patch.object(strategy, "_crawl_web", new_callable=AsyncMock) as render:
            await strategy.crawl(raw, config=cfg)
            render.assert_awaited_once_with(raw, cfg)
        self.assertEqual(self.policy.run_config({"screenshot_wait_for": 100}).screenshot_wait_for, 60)

    async def test_restricted_fields_and_builders(self):
        for build, names in (
            (self.policy.browser_config, ("headers", "extra_args", "proxy_config", "proxy", "cdp_url",
                                          "storage_state", "cookies", "user_agent", "ignore_https_errors")),
            (self.policy.run_config, ("headers", "url", "base_url", "actions", "hooks", "hooks_config",
                                      "js_code", "js_code_before_wait", "c4a_script", "process_in_browser",
                                      "proxy_config", "deep_crawl_strategy", "link_preview_config")),
        ):
            for name in names:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    build({name: None})
        for config in ({"browser_type": "firefox"}, {"browser_mode": "builtin"}, {"headless": False}):
            with self.assertRaises(ValueError):
                self.policy.browser_config(config)
        for config in (
            {"type": "BrowserConfig", "params": {}}, {"wait_for": "js:condition"},
            {"wait_for": "css:"}, {"wait_for": ["body"]}, {"wait_for": " "},
            {"wait_for": "function()"}, {"delay_before_return_html": float("inf")},
            {"extraction_strategy": {"type": "CosineStrategy", "params": {}}},
            {"scraping_strategy": {"type": "PDFContentScrapingStrategy", "params": {"image_save_dir": "out"}}},
            {"markdown_generator": {"type": "DefaultMarkdownGenerator", "params": {
                "content_filter": {"type": "LLMContentFilter", "params": {}}}}},
            {"cache_mode": {"type": "dict", "value": {}}}, {"url_matcher": object()},
        ):
            with self.subTest(config=config), self.assertRaises(ValueError):
                self.policy.run_config(config)

    async def test_pdf_pool_pin_and_tls(self):
        with _PinnedRequests.Session() as session:
            self.assertFalse(session.trust_env)
            req = requests.Request("GET", "https://docs.example:8443/doc.pdf").prepare()
            adapter = session.get_adapter(req.url)
            pool = adapter.get_connection_with_tls_context(req, True)
            self.assertEqual((pool.host, pool.port), (PUBLIC, 8443))
            self.assertEqual(req.headers["Host"], "docs.example:8443")
            self.assertEqual(pool.assert_hostname, "docs.example")
            self.assertEqual(pool.conn_kw["server_hostname"], "docs.example")
            self.resolve.assert_called_once_with("docs.example", 8443)

    async def test_pdf_redirect_and_peer_checks(self):
        cfg = self.policy.run_config({"scraping_strategy": {
            "type": "PDFContentScrapingStrategy", "params": {"max_redirects": 50}}})
        strategy = cfg.scraping_strategy
        self.assertIsInstance(strategy, pdf.PDFContentScrapingStrategy)
        self.assertEqual(strategy.max_redirects, 5)
        self.assertTrue(callable(strategy.url_validator))
        with self.assertRaises(broker.EgressBlocked):
            strategy._get_pdf_path("raw:<p>Inline</p>")
        response = Mock(status_code=302, headers={"location": "https://other.example/file.pdf"})
        self.resolve.side_effect = lambda host, port: answers(PUBLIC if host == "docs.example" else "10.0.0.1")
        with patch.object(requests.Session, "get", return_value=response) as get, \
                patch.object(strategy, "_peer_ip", return_value=PUBLIC):
            with self.assertRaises(broker.EgressBlocked):
                strategy._fetch_with_redirect_checks(requests, "https://docs.example/doc.pdf")
            get.assert_called_once()
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            response.close.assert_called_once()
        for peer, error in (("127.0.0.1", broker.EgressBlocked), (None, RuntimeError)):
            with patch.object(strategy, "_peer_ip", return_value=peer), self.assertRaises(error):
                strategy._check_peer_ip(Mock())

    def test_docker_aliases_share_implementation(self):
        docker = Path(__file__).resolve().parents[2] / "deploy" / "docker"
        with patch.object(sys, "path", [str(docker), *sys.path]):
            self.assertIs(importlib.import_module("egress_broker"), broker)
            self.assertIs(importlib.import_module("egress_proxy"), egress_proxy)
