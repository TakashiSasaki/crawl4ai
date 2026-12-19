"""Exercise a real HTTP facade against a bounded, authenticated SSE fixture."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
import logging
from pathlib import Path
import socket
import tempfile
import unittest

import httpx
from mcp import ClientSession, McpError, types as t
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.sse import SseServerTransport
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
import uvicorn

from server import Settings, create_app, read_authorization
from version import UPSTREAM_VERSION

logging.getLogger("mcp.client.sse").setLevel(logging.CRITICAL)
logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def serve(app, sock=None):
    if sock is None:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    sock.setblocking(False)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(5):
            while not server.started:
                if task.done():
                    await task
                await asyncio.sleep(0.01)
        yield port
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)
        sock.close()


class FixtureBackend:
    def __init__(self):
        self.authorizations = []
        self.requests = []
        self.fail_next_connection = False
        self.active = 0
        self.max_active = 0
        self.slow_delay = 0.4
        self.health_version = UPSTREAM_VERSION
        self.tool = t.Tool(
            name="echo", description="Fixture tool", inputSchema={
                "type": "object", "properties": {"value": {"type": "string"}},
                "required": ["value"], "additionalProperties": False,
            },
            outputSchema={"type": "object", "properties": {"value": {"type": "string"}}},
            annotations=t.ToolAnnotations(readOnlyHint=True, destructiveHint=False),
            _meta={"fixture": {"preserve": True}},
        )
        self.server = Server("fixture-crawl4ai", version="0.9.5")

        async def list_tools(req):
            self.requests.append(req)
            return t.ServerResult(t.ListToolsResult(
                tools=[self.tool, *[t.Tool(name=name,inputSchema={"type":"object"})
                                   for name in ("error","rpc_error","slow")]], nextCursor="next-page", _meta={"page": 1},
            ))

        async def call_tool(req):
            self.requests.append(req)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            try:
                if req.params.name == "rpc_error":
                    raise McpError(t.ErrorData(code=t.INVALID_PARAMS, message="Fixture rejects these parameters"))
                if req.params.name == "slow":
                    await asyncio.sleep(self.slow_delay)
                if req.params.name == "error":
                    result = t.CallToolResult(isError=True,
                        content=[t.TextContent(type="text", text="Fixture tool failed")],
                        _meta={"error": "fixture"})
                else:
                    await asyncio.sleep(0.02)
                    value = req.params.arguments.get("value", "")
                    result = t.CallToolResult(
                        content=[t.TextContent(type="text", text=value),
                                 t.ImageContent(type="image", data="aGVsbG8=", mimeType="image/png")],
                        structuredContent={"value": value}, isError=False,
                        _meta={"fixture": "rich-result"},
                    )
                return t.ServerResult(result)
            finally:
                self.active -= 1

        self.server.request_handlers[t.ListToolsRequest] = list_tools
        self.server.request_handlers[t.CallToolRequest] = call_tool

        async def list_resources(req):
            self.requests.append(req)
            return t.ServerResult(t.ListResourcesResult(resources=[t.Resource(
                uri="fixture://page", name="page", mimeType="text/plain")]))

        async def list_templates(req):
            return t.ServerResult(t.ListResourceTemplatesResult(resourceTemplates=[]))

        async def read_resource(req):
            self.requests.append(req)
            return t.ServerResult(t.ReadResourceResult(contents=[t.TextResourceContents(
                uri=req.params.uri, text="Fixture resource", mimeType="text/plain")]))

        self.server.request_handlers[t.ListResourcesRequest] = list_resources
        self.server.request_handlers[t.ListResourceTemplatesRequest] = list_templates
        self.server.request_handlers[t.ReadResourceRequest] = read_resource
        sse = SseServerTransport("/mcp/messages/")
        owner = self

        class SSE:
            async def __call__(self, scope, receive, send):
                async with sse.connect_sse(scope, receive, send) as streams:
                    await owner.server.run(*streams, owner.server.create_initialization_options())

        inner = Starlette(routes=[Route("/mcp/sse", SSE()),
                                  Mount("/mcp/messages", app=sse.handle_post_message)])

        async def app(scope, receive, send):
            if scope["type"] == "http":
                if scope["path"] == "/health":
                    if self.health_version is None:
                        return await Response(status_code=503)(scope, receive, send)
                    return await JSONResponse({"status": "ok", "version": self.health_version})(scope, receive, send)
                header = dict(scope["headers"]).get(b"authorization", b"").decode()
                self.authorizations.append((scope["method"], header))
                if header != "Bearer fixture-only-secret":
                    return await Response(status_code=401)(scope, receive, send)
                if self.fail_next_connection and scope["path"] == "/mcp/sse":
                    self.fail_next_connection = False
                    return await Response("internal body must stay private", status_code=503)(scope, receive, send)
            await inner(scope, receive, send)
        self.app = app


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Keep debug-mode stall reporting useful without flagging normal local MCP round trips.
        asyncio.get_running_loop().slow_callback_duration = 2.0
        self.temp = tempfile.TemporaryDirectory()
        self.auth = Path(self.temp.name) / "authorization"
        self.auth.write_text("Bearer fixture-only-secret\n")
        self.auth.chmod(0o600)
        self.backend = FixtureBackend()
        self.backend_context = serve(self.backend.app)
        self.backend_port = await self.backend_context.__aenter__()
        self.settings = Settings(
            auth_file=self.auth,
            storage_dir=Path(self.temp.name)/"content",
            upstream_sse_url=f"http://127.0.0.1:{self.backend_port}/mcp/sse",
            call_timeout=3, connect_timeout=1,
        )

    async def asyncTearDown(self):
        await self.backend_context.__aexit__(None, None, None)
        self.temp.cleanup()

    @asynccontextmanager
    async def adapter(self, **overrides):
        # The actual ephemeral HTTP port is supplied in Host, matching Caddy's
        # fixed upstream Host header in production.
        app = create_app(replace(self.settings, **overrides))
        async with serve(app) as port:
            async with httpx.AsyncClient(headers={"Host": "127.0.0.1:8784"}) as client:
                async with streamable_http_client(
                    f"http://127.0.0.1:{port}/mcp", http_client=client,
                ) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        init = await session.initialize()
                        yield session, init, port

    async def test_catalog_preserves_schema_annotations_metadata_and_pagination(self):
        async with self.adapter() as (session, init, _):
            self.assertIsNotNone(init.capabilities.tools)
            self.assertIsNotNone(init.capabilities.resources)
            self.assertIsNone(init.capabilities.prompts)
            self.assertIn("cache_mode", init.instructions)
            self.assertIn("bypass", init.instructions)
            from crawl4ai.agent_mcp.server import _BenignDiscoverProbeFilter
            import logging
            flt = _BenignDiscoverProbeFilter()
            discover_rec = logging.LogRecord(
                "root", logging.WARNING, "", 0,
                "Failed to validate request: 31 validation errors for ClientRequest\n"
                "  Input should be 'ping' [type=literal_error, input_value='server/discover', input_type=str]",
                (), None,
            )
            other_rec = logging.LogRecord(
                "root", logging.WARNING, "", 0,
                "Failed to validate request: invalid params", (), None,
            )
            self.assertFalse(flt.filter(discover_rec))
            self.assertTrue(flt.filter(other_rec))
            request = t.ListToolsRequest(method="tools/list", params=t.PaginatedRequestParams(cursor="page-2", _meta={"client": "test"}))
            result = await session.send_request(t.ClientRequest(request), t.ListToolsResult)
            self.assertEqual(result.tools[0].model_dump(), self.backend.tool.model_dump())
            self.assertEqual(result.nextCursor, "next-page")
            self.assertEqual(result.meta, {"page": 1})
        forwarded = self.backend.requests[-1]
        self.assertEqual(forwarded.params.cursor, "page-2")
        self.assertEqual(forwarded.params.meta.model_extra["client"], "test")
        self.assertTrue(any(method == "GET" for method, _ in self.backend.authorizations))
        self.assertTrue(any(method == "POST" for method, _ in self.backend.authorizations))
        self.assertTrue(all(header == "Bearer fixture-only-secret" for _, header in self.backend.authorizations))

    async def test_rich_tool_result_and_request_metadata_are_preserved(self):
        async with self.adapter() as (session, _, _):
            request = t.CallToolRequest(method="tools/call", params=t.CallToolRequestParams(
                name="echo", arguments={"value": "日本語"}, _meta={"client": "origin"}))
            result = await session.send_request(t.ClientRequest(request), t.CallToolResult)
            self.assertFalse(result.isError)
            self.assertEqual(result.structuredContent, {"value": "日本語"})
            self.assertEqual(result.content[1].type, "image")
            self.assertEqual(result.meta, {"fixture": "rich-result"})
            self.assertEqual(self.backend.requests[-1].params.meta.model_extra["client"], "origin")

    async def test_tool_error_and_rpc_error_retain_their_original_meaning(self):
        async with self.adapter() as (session, _, _):
            result = await session.call_tool("error", {})
            self.assertTrue(result.isError)
            self.assertEqual(result.meta, {"error": "fixture"})
            with self.assertRaises(McpError) as caught:
                await session.call_tool("rpc_error", {})
            self.assertEqual(caught.exception.error.code, t.INVALID_PARAMS)
            self.assertEqual(caught.exception.error.message, "Fixture rejects these parameters")
            result = await session.call_tool("echo", {"value": "after-error"})
            self.assertEqual(result.structuredContent["value"], "after-error")

    async def test_resource_operations_are_forwarded(self):
        async with self.adapter() as (session, _, _):
            result = await session.list_resources()
            self.assertEqual(str(result.resources[0].uri), "fixture://page")
            result = await session.read_resource("fixture://page")
            self.assertEqual(result.contents[0].text, "Fixture resource")
            result = await session.list_resource_templates()
            self.assertEqual(result.resourceTemplates, [])

    async def test_concurrent_calls_do_not_mix_results(self):
        async with self.adapter() as (session, _, _):
            results = await asyncio.gather(*[
                session.call_tool("echo", {"value": str(i)}) for i in range(4)
            ])
            self.assertEqual([r.structuredContent["value"] for r in results], ["0", "1", "2", "3"])
            self.assertGreater(self.backend.max_active, 1)

    async def test_connection_failure_is_redacted_and_next_request_recovers(self):
        async with self.adapter() as (session, _, _):
            self.backend.fail_next_connection = True
            result = await session.call_tool("echo", {"value": "fail-once"})
            self.assertTrue(result.isError)
            self.assertEqual(result.structuredContent["error"]["reason"], "backend_transport_failure")
            serialized = result.model_dump_json()
            self.assertNotIn("internal body", serialized)
            self.assertNotIn("fixture-only-secret", serialized)
            result = await session.call_tool("echo", {"value": "recovered"})
            self.assertEqual(result.structuredContent["value"], "recovered")
            self.assertEqual(len([r for r in self.backend.requests if isinstance(r, t.CallToolRequest)]), 1)

    async def test_timeout_is_not_replayed_and_service_recovers(self):
        # A cold SSE handshake and lazy catalog lookup can exceed 160 ms.
        # Prime the catalog and give the actual slow call time to reach the fixture.
        self.backend.slow_delay = 3
        async with self.adapter(call_timeout=1.5) as (session, _, _):
            warmup = await session.call_tool("echo", {"value": "warmup"})
            self.assertEqual(warmup.structuredContent["value"], "warmup")
            self.backend.requests.clear()
            result = await session.call_tool("slow", {"value": "too-slow"})
            self.assertTrue(result.isError)
            self.assertEqual(result.structuredContent["error"]["reason"], "backend_timeout")
            result = await session.call_tool("echo", {"value": "next"})
            self.assertEqual(result.structuredContent["value"], "next")
            self.assertEqual([r.params.name for r in self.backend.requests if isinstance(r, t.CallToolRequest)],
                             ["slow", "echo"])

    async def test_concurrency_limit_returns_busy_without_starting_extra_work(self):
        async with self.adapter(max_concurrency=1, queue_timeout=0.03) as (session, _, _):
            slow = asyncio.create_task(session.call_tool("slow", {"value": "one"}))
            async with asyncio.timeout(2):
                while self.backend.active == 0:
                    await asyncio.sleep(0.005)
            busy = await session.call_tool("echo", {"value": "two"})
            self.assertTrue(busy.isError)
            self.assertIn("busy", busy.content[0].text)
            self.assertEqual(busy.structuredContent["error"]["code"], "backend_busy")
            self.assertEqual(busy.structuredContent["error"]["reason"], "queue_timeout")
            self.assertIs(busy.structuredContent["error"]["retryable"], True)
            self.assertEqual(busy.structuredContent["error"]["retry_after_seconds"], 5)
            await slow
            self.assertEqual(len([r for r in self.backend.requests if isinstance(r, t.CallToolRequest)]), 1)

    async def test_backend_auth_failure_is_redacted_and_rotated_file_is_reloaded(self):
        async with self.adapter() as (session, _, _):
            self.auth.write_text("Bearer wrong-fixture-credential")
            result = await session.call_tool("echo", {"value": "denied"})
            self.assertTrue(result.isError)
            self.assertNotIn("wrong-fixture-credential", result.model_dump_json())
            self.auth.write_text("Bearer fixture-only-secret")
            result = await session.call_tool("echo", {"value": "authorized"})
            self.assertEqual(result.structuredContent["value"], "authorized")

    async def test_invalid_host_origin_and_non_mcp_routes_are_rejected(self):
        async with self.adapter() as (_, _, port):
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers={"Host": "127.0.0.1:8784"}) as client:
                body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
                headers = {"Accept": "application/json, text/event-stream"}
                response = await client.post("/mcp", json=body, headers={**headers, "Host": "attacker.invalid"})
                self.assertEqual(response.status_code, 421)
                response = await client.post("/mcp", json=body, headers={**headers, "Origin": "https://attacker.invalid"})
                self.assertEqual(response.status_code, 403)
                for path in ["/crawl", "/mcp/sse", "/mcp/messages", "/openapi.json", "/monitor", "/.well-known/oauth-protected-resource"]:
                    self.assertEqual((await client.get(path)).status_code, 404, path)
                self.assertEqual((await client.get("/healthz")).headers["cache-control"], "no-store")
                self.assertEqual((await client.get("/")).status_code, 200)

    async def test_health_separates_observed_backend_identity_from_adapter_build(self):
        async with self.adapter() as (_, init, port):
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
                for observed, status in ((UPSTREAM_VERSION, "ok"), ("9.9.9", "version_mismatch"),
                                         (None, "unverified")):
                    with self.subTest(status=status):
                        self.backend.health_version = observed
                        response = await client.get("/healthz")
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json()["version"], init.serverInfo.version)
                        self.assertEqual(response.json()["upstream_version"], observed)
                        self.assertEqual(response.json()["upstream_expected_version"], UPSTREAM_VERSION)
                        self.assertEqual(response.json()["upstream_status"], status)

    async def test_stateless_transport_uses_json_and_does_not_create_session_ids(self):
        async with self.adapter() as (_, _, port):
            async with httpx.AsyncClient(headers={"Host": "127.0.0.1:8784"}) as client:
                response = await client.post(f"http://127.0.0.1:{port}/mcp", json={
                    "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                        "protocolVersion": "2025-11-25", "capabilities": {},
                        "clientInfo": {"name": "fixture", "version": "1"},
                    }}, headers={"Accept": "application/json, text/event-stream"})
                self.assertEqual(response.status_code, 200)
                self.assertIn("application/json", response.headers["content-type"])
                self.assertNotIn("mcp-session-id", response.headers)
                self.assertEqual(response.json()["result"]["serverInfo"]["name"], "Crawl4AI HTTP Adapter")


class ConfigurationTests(unittest.TestCase):
    def test_upstream_url_cannot_embed_credentials_or_leave_loopback(self):
        for url in ["https://example.com/mcp/sse", "http://token@127.0.0.1/mcp/sse",
                    "http://127.0.0.1/mcp/sse?token=secret", "file:///mcp/sse"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                Settings(upstream_sse_url=url)

    def test_invalid_timeouts_and_capacity_are_rejected(self):
        for kwargs in [{"call_timeout": 0}, {"connect_timeout": float("inf")},
                       {"queue_timeout": -1}, {"max_concurrency": 0}]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Settings(**kwargs)

    def test_authorization_file_must_be_private_and_single_line(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "authorization"
            path.write_text("Bearer fixture-only-secret")
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                read_authorization(path)
            path.chmod(0o600)
            self.assertEqual(read_authorization(path), "Bearer fixture-only-secret")
            path.write_text("Bearer fixture\nInjected: header")
            with self.assertRaises(ValueError):
                read_authorization(path)


if __name__ == "__main__":
    unittest.main()
