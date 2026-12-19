"""Agent recovery, paired extraction and rendered-page waiting contracts.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
import json
import unittest

from mcp import types as t

import test_agent_features as fixtures
from agent_tools import ARRAY_EXTRACTION_EXAMPLE
from _facade.agent_mcp.page_fetch import cache_report


class FollowupTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.AgentFeatureTests.asyncSetUp
    asyncTearDown = fixtures.AgentFeatureTests.asyncTearDown
    facade = fixtures.AgentFeatureTests.facade

    async def test_page_cache_modes_and_waiting_conflicts(self):
        url = "https://fixture.example/"
        async with self.facade() as (session, _):
            for mode in ("bypass", "enabled", "read_only", "write_only"):
                with self.subTest(mode=mode):
                    result = await session.call_tool("md", {"url": url, "filter_type": "raw", "cache_mode": mode})
                    self.assertFalse(result.isError)
                    self.assertEqual(result.structuredContent["cache_mode"], mode)
                    self.assertEqual(result.structuredContent["cache_status"], "fetched")
                    request = [r for r in self.backend.requests if isinstance(r, t.CallToolRequest)][-1]
                    params = request.params.arguments["crawler_config"]["params"]
                    if mode == "bypass":
                        self.assertNotIn("cache_mode", params)
                    else:
                        self.assertEqual(params["cache_mode"]["params"], mode)
            before = sum(isinstance(r, t.CallToolRequest) for r in self.backend.requests)
            for extra in ({"cache_mode": "enabled", "wait_for_selector": "body"},
                          {"cache_mode": "read_only", "delay_seconds": 1},
                          {"cache_mode": "enabled", "cache_revision": "1"}):
                result = await session.call_tool("md", {"url": url, **extra})
                self.assertTrue(result.isError)
            self.assertEqual(sum(isinstance(r, t.CallToolRequest) for r in self.backend.requests), before)

    async def test_extraction_and_html_accept_cache_modes(self):
        url = "https://fixture.example/"
        cases = (
            ("html", {"url": url}),
            ("extract_by_selector", {"url": url, "css_selector": "h1"}),
            ("extract_json", {"url": url, "json_schema": {"type": "object", "properties": {
                "heading": {"type": "string", "x-selector": "h1"}}}}),
        )
        async with self.facade() as (session, _):
            for name, args in cases:
                with self.subTest(tool=name):
                    result = await session.call_tool(name, {**args, "cache_mode": "read_only"})
                    self.assertFalse(result.isError)
                    self.assertEqual(result.structuredContent["cache_mode"], "read_only")
                    self.assertIn("status_code", result.structuredContent)
                    self.assertIn("http_status_verified", result.structuredContent)
                    request = [r for r in self.backend.requests if isinstance(r, t.CallToolRequest)][-1]
                    self.assertEqual(request.params.arguments["crawler_config"]["params"]["cache_mode"]["params"], "read_only")

    def test_cache_hit_report_preserves_timestamp(self):
        report = cache_report({"cache_status": "hit", "cached_at": 1700000000}, "enabled", None)
        self.assertEqual(report, {"cache_mode": "enabled", "cache_status": "hit",
                                  "cached_at": "2023-11-14T22:13:20+00:00"})

    async def test_argument_errors_name_keys_paths_and_constraints_without_values(self):
        crawl = next(tool for tool in self.backend.tools if tool.name == "crawl")
        crawl.inputSchema["properties"]["browser_config"] = {"anyOf": [
            {"type": "object", "properties": {"headless": {"type": "boolean"}}, "additionalProperties": False},
            {"type": "null"},
        ]}
        async with self.facade() as (session, _):
            async def invalid(name, args):
                result = await session.call_tool(name, args)
                self.assertTrue(result.isError)
                self.assertNotIn("private-argument-value", result.model_dump_json())
                self.assertEqual(result.structuredContent["error"]["code"], "invalid_arguments")
                return result.structuredContent["error"]
            error = await invalid("md", {"url": "https://fixture.example/", "limit": "private-argument-value"})
            self.assertEqual(error["unknown_parameters"], ["limit"])
            self.assertIn("chunk_size", error["allowed_parameters"])
            error = await invalid("crawl", {"urls": ["https://fixture.example/"],
                                            "browser_config": {"headles": "private-argument-value"}})
            self.assertEqual(error["parameter_path"], ["browser_config"])
            self.assertEqual(error["unknown_parameters"], ["headles"])
            error = await invalid("md", {})
            self.assertEqual(error["missing_parameters"], ["url"])
            error = await invalid("md", {"url": "https://fixture.example/", "chunk_size": "private-argument-value"})
            self.assertEqual(error["parameter_path"], ["chunk_size"])
            self.assertEqual(error["expected_types"], ["integer"])
            error = await invalid("md", {"url": "https://fixture.example/", "chunk_size": 20001})
            self.assertEqual(error["constraint"], "maximum")
            self.assertEqual(error["limit"], 20000)
        self.assertFalse(any(isinstance(req, t.CallToolRequest) for req in self.backend.requests))

    async def test_unknown_parameter_diagnostics_have_bounded_names_and_response_size(self):
        args = {"url": "https://fixture.example/", **{str(i) + "x" * 100: "secret-value" for i in range(200)}}
        async with self.facade() as (session, _):
            result = await session.call_tool("md", args)
            error = result.structuredContent["error"]
            self.assertTrue(error["parameters_truncated"])
            self.assertLessEqual(len(error["unknown_parameters"]), 20)
            self.assertTrue(all(len(name) <= 80 for name in error["unknown_parameters"]))
            self.assertLess(len(json.dumps(error)), 8000)
            self.assertNotIn("secret-value", result.model_dump_json())

    async def test_document_retention_survives_service_reopen_and_missing_id_has_recovery(self):
        async with self.facade() as (session, _):
            first = (await session.call_tool("md", {"url": "https://fixture.example/"})).structuredContent
            self.assertIsNone(first["expires_at"])
        before = sum(isinstance(req, t.CallToolRequest) for req in self.backend.requests)
        async with self.facade() as (session, _):
            saved = (await session.call_tool("read_document", {"document_id": first["document_id"]})).structuredContent
            self.assertEqual(saved["content"], first["content"])
            self.assertEqual(saved["stored_at"], first["stored_at"])
            self.assertIsNone(saved["expires_at"])
            missing = await session.call_tool("read_document", {"document_id": "f" * 64})
            self.assertTrue(missing.isError)
            self.assertEqual(missing.structuredContent["error"]["code"], "document_not_found")
            self.assertIn("original retrieval", missing.structuredContent["error"]["message"])
            self.assertIn("cannot be recovered", missing.structuredContent["error"]["message"])
        self.assertEqual(sum(isinstance(req, t.CallToolRequest) for req in self.backend.requests), before)

    async def test_published_table_schema_extracts_rows_and_omits_missing_optional_fields(self):
        self.backend.html = """<html><body><table><tr><th>Name</th><th>Link</th></tr>
        <tr><td>Apple</td><td><a href='/apple'>Details</a></td></tr>
        <tr><td>Pear</td><td></td></tr></table></body></html>"""
        async with self.facade() as (session, _):
            result = await session.call_tool("extract_json", {"url": "https://fixture.example/", "json_schema": ARRAY_EXTRACTION_EXAMPLE})
            self.assertFalse(result.isError)
            self.assertEqual(result.structuredContent["data"], [{"title": "Apple", "url": "https://fixture.example/apple"}, {"title": "Pear"}])
            tool = next(tool for tool in (await session.list_tools()).tools if tool.name == "extract_json")
            self.assertIn(json.dumps(ARRAY_EXTRACTION_EXAMPLE, separators=(",", ":")), tool.description)

    async def test_paired_attributes_use_one_fetch_and_resolve_base_and_redirect_urls(self):
        self.backend.redirected_url = "https://final.example/news/page.html"
        self.backend.html = """<html><head><base href='../assets/'></head><body>
        <a href='story'>First story</a><a>Missing link</a><a href='/root'>Root link</a></body></html>"""
        async with self.facade() as (session, _):
            result = await session.call_tool("extract_by_selector", {
                "url": "https://origin.example/landing", "css_selector": "a", "attributes": ["text", "href"]})
            self.assertFalse(result.isError)
            self.assertEqual(result.structuredContent["items"], [
                {"text": "First story", "href": "https://final.example/assets/story"},
                {"text": "Missing link", "href": None},
                {"text": "Root link", "href": "https://final.example/root"},
            ])
            self.assertEqual(sum(isinstance(req, t.CallToolRequest) for req in self.backend.requests), 1)
            paged = (await session.call_tool("extract_by_selector", {
                "url": "https://origin.example/landing", "css_selector": "a", "attributes": ["text", "href"],
                "offset": 1, "limit": 1})).structuredContent
            self.assertEqual(paged["items"], [{"text": "Missing link", "href": None}])
            self.assertEqual(paged["next_offset"], 2)
            legacy = (await session.call_tool("extract_by_selector", {
                "url": "https://origin.example/landing", "css_selector": "a", "attribute": "href"})).structuredContent
            # The legacy single-attribute form preserves the raw HTML values.
            self.assertEqual(legacy["items"], ["story", None, "/root"])
            text = (await session.call_tool("extract_by_selector", {
                "url": "https://origin.example/landing", "css_selector": "a"})).structuredContent
            self.assertEqual(text["items"], ["First story", "Missing link", "Root link"])
        # Without a base element, the redirected URL is still used.
        self.backend.html = "<html><body><a href='other'>Other</a></body></html>"
        async with self.facade() as (session, _):
            result = await session.call_tool("extract_by_selector", {
                "url": "https://origin.example/landing", "css_selector": "a", "attributes": ["href"]})
            self.assertEqual(result.structuredContent["items"], [{"href": "https://final.example/news/other"}])

    async def test_attribute_conflicts_and_invalid_lists_are_rejected_before_fetch(self):
        invalid = [
            {"attributes": ["text", "href"], "attribute": "href"},
            {"attributes": ["text"], "include_html": True},
            {"attributes": []}, {"attributes": ["href", "href"]},
            {"attributes": [str(i) for i in range(11)]},
        ]
        async with self.facade() as (session, _):
            for options in invalid:
                with self.subTest(options=options):
                    result = await session.call_tool("extract_by_selector", {
                        "url": "https://fixture.example/", "css_selector": "a", **options})
                    self.assertTrue(result.isError)
                    self.assertEqual(result.structuredContent["error"]["code"], "invalid_arguments")
        self.assertFalse(any(isinstance(req, t.CallToolRequest) for req in self.backend.requests))

    async def test_large_attribute_result_is_saved_and_reconstructable(self):
        title = "日本語😀" * 7000
        self.backend.html = "<html><body><a href='/story'>" + title + "</a></body></html>"
        async with self.facade() as (session, _):
            result = await session.call_tool("extract_by_selector", {
                "url": "https://fixture.example/", "css_selector": "a", "attributes": ["text", "href"]})
            payload = result.structuredContent
            self.assertTrue(payload["has_more"])
            self.assertLessEqual(payload["returned_chars"], 10000)
            content = payload["content"]
            offset = payload["next_offset"]
            before = sum(isinstance(req, t.CallToolRequest) for req in self.backend.requests)
            while offset is not None:
                part = (await session.call_tool("read_document", {"document_id": payload["document_id"], "offset": offset})).structuredContent
                content += part["content"]
                offset = part["next_offset"]
            self.assertEqual(json.loads(content)["items"], [{"text": title, "href": "https://fixture.example/story"}])
            self.assertEqual(sum(isinstance(req, t.CallToolRequest) for req in self.backend.requests), before)

    async def test_waiting_markdown_preserves_filter_modes_and_uses_fresh_css_only_crawl(self):
        self.backend.markdown = "Before context.\n\nRare astronomy discovery.\n\nAfter context.\n\nUnrelated shopping."
        self.backend.fit_markdown = "# Fit content\n\nReadable article."
        async with self.facade() as (session, _):
            for filtering in ("raw", "fit", "bm25"):
                args = {"url": "https://fixture.example/", "filter_type": filtering, "cache_revision": "1",
                        "wait_for_selector": ".product", "wait_timeout_ms": 750, "delay_seconds": 0.1}
                if filtering == "bm25":
                    args.update(query="astronomy", context_paragraphs=0)
                result = await session.call_tool("md", args)
                self.assertFalse(result.isError)
                value = result.structuredContent
                if filtering == "raw": self.assertEqual(value["content"], self.backend.markdown)
                elif filtering == "fit": self.assertIn("Readable article", value["content"])
                else:
                    self.assertIn("astronomy", value["content"])
                    self.assertNotIn("shopping", value["content"])
                    self.assertNotIn("Before context", value["content"])
                self.assertFalse(value["cache_read"])
                self.assertEqual(value["wait"]["timeout_ms"], 750)
                native = [req for req in self.backend.requests if isinstance(req, t.CallToolRequest)][-1]
                self.assertEqual(native.params.name, "crawl")
                params = native.params.arguments["crawler_config"]["params"]
                self.assertEqual(params["wait_for"], "css:.product")
                self.assertEqual(params["wait_for_timeout"], 750)
                self.assertEqual(params["delay_before_return_html"], 0.1)
                self.assertEqual(params["cache_mode"]["params"], "write_only")
                self.assertNotIn("js_code", params)
            # Zero extra delay keeps default cache semantics (no write_only / delay_before_return_html).
            await session.call_tool("md", {"url": "https://fixture.example/", "delay_seconds": 0})
            native = [req for req in self.backend.requests if isinstance(req, t.CallToolRequest)][-1]
            self.assertEqual(native.params.name, "crawl")
            params = native.params.arguments["crawler_config"]["params"]
            self.assertNotIn("cache_mode", params)
            self.assertNotIn("delay_before_return_html", params)

    async def test_both_extractors_and_delay_only_markdown_share_wait_configuration(self):
        async with self.facade() as (session, _):
            selector = await session.call_tool("extract_by_selector", {
                "url": "https://fixture.example/", "css_selector": "a", "attributes": ["text", "href"],
                "wait_for_selector": ".product"})
            self.assertFalse(selector.isError)
            structured = await session.call_tool("extract_json", {
                "url": "https://fixture.example/", "wait_for_selector": ".product", "delay_seconds": 0.2,
                "json_schema": {"type": "object", "properties": {"heading": {"type": "string", "x-selector": "h1"}}}})
            self.assertFalse(structured.isError)
            self.assertEqual(structured.structuredContent["data"]["heading"], "Products")
            delay = await session.call_tool("md", {"url": "https://fixture.example/", "delay_seconds": 0.1})
            self.assertFalse(delay.isError)
            params = [req for req in self.backend.requests if isinstance(req, t.CallToolRequest)][-1].params.arguments["crawler_config"]["params"]
            self.assertNotIn("wait_for", params)
            self.assertEqual(params["delay_before_return_html"], 0.1)

    async def test_invalid_waiting_options_fail_before_fetch(self):
        invalid = [
            {"wait_for_selector": "js:() => true"},
            {"wait_for_selector": " "}, {"wait_for_selector": "[invalid"},
            {"wait_timeout_ms": 500}, {"wait_for_selector": "body", "wait_timeout_ms": 30001},
            {"delay_seconds": 11}, {"filter_type": "llm", "wait_for_selector": "body"},
            {"url": "raw:<html><body>Fixture</body></html>", "delay_seconds": 0.5},
        ]
        async with self.facade() as (session, _):
            for options in invalid:
                with self.subTest(options=options):
                    result = await session.call_tool("md", {"url": "https://fixture.example/", **options})
                    self.assertTrue(result.isError)
                    self.assertEqual(result.structuredContent["error"]["code"], "invalid_arguments")
        self.assertFalse(any(isinstance(req, t.CallToolRequest) for req in self.backend.requests))

    async def test_wait_timeout_is_distinct_from_empty_extraction_and_navigation_failure(self):
        async with self.facade() as (session, _):
            empty = await session.call_tool("extract_by_selector", {
                "url": "https://fixture.example/", "css_selector": ".missing", "wait_for_selector": "body"})
            self.assertFalse(empty.isError)
            self.assertEqual(empty.structuredContent["total_matches"], 0)
            self.backend.crawl_error = "Wait condition failed: Timeout after 25ms waiting for selector '#never'"
            failure = await session.call_tool("extract_by_selector", {
                "url": "https://fixture.example/", "css_selector": "a", "wait_for_selector": "#never", "wait_timeout_ms": 25})
            self.assertTrue(failure.isError)
            self.assertEqual(failure.structuredContent["error"]["code"], "wait_timeout")
            self.backend.crawl_error = "Navigation timeout while opening the page"
            failure = await session.call_tool("md", {"url": "https://fixture.example/", "wait_for_selector": "body"})
            self.assertTrue(failure.isError)
            self.assertEqual(failure.structuredContent["error"]["code"], "crawl_failed")
            self.assertEqual(failure.structuredContent["error"]["reason"], "navigation_failed")
