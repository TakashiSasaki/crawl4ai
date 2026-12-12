"""Exercise the facade with a local backend and the original adapter dependencies."""
import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from mcp import types as t

from _facade.agent_mcp import server
from _facade.agent_mcp.tool_errors import ToolFailure, UpstreamUnavailable


class FacadePackageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.settings = server.Settings(
            storage_dir=Path(root.name) / "store", auth_file=Path(root.name) / "absent",
            max_concurrency=1, queue_timeout=0.05, call_timeout=1,
        )

    async def test_default_backend_lifespan_health_and_assets(self):
        backend = AsyncMock()
        native = Mock(NativeBackend=Mock(return_value=backend))
        with patch.dict(sys.modules, {server.__package__ + ".native": native}), \
                patch.object(server, "read_authorization", side_effect=AssertionError), \
                patch.object(httpx.AsyncClient, "get", side_effect=AssertionError):
            app = server.create_app(self.settings)
            native.NativeBackend.assert_called_once_with(self.settings)
            backend.start.assert_not_awaited()
            async with app.router.lifespan_context(app):
                backend.start.assert_awaited_once()
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app),
                                             base_url="http://127.0.0.1:8784") as client:
                    health = (await client.request("GET", "/healthz")).json()
                    self.assertEqual(health["upstream_transport"], "native")
                    self.assertEqual(health["upstream_status"], "ok")
                    self.assertEqual(health["version"], health["upstream_version"])
                    self.assertEqual(health["version"], health["upstream_expected_version"])
                    self.assertRegex(health["version"], r"^0\.9\.6\+local\.[a-f0-9]{12}(\.dirty)?$")
                    response = await client.post("/mcp", headers={"Accept": "application/json, text/event-stream"},
                        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                            "protocolVersion": "2025-11-25", "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"}}})
                    info = response.json()["result"]["serverInfo"]
                    self.assertEqual(info["version"], health["version"])
                    self.assertEqual(info["icons"], (await client.request("GET", "/server-icons.json")).json())
                    web = Path(server.__file__).parent / "web"
                    for url, filename in (("/", "index.html"), ("/icon.svg", "favicon.svg"),
                                          ("/icons/icon-512.png", "icons/icon-512.png")):
                        self.assertEqual((await client.request("GET", url)).content, (web / filename).read_bytes())
                    self.assertEqual((await client.request("GET", "/data/catalog.json")).status_code, 404)
            backend.close.assert_awaited_once()

    async def test_failed_start_never_serves_and_closes(self):
        backend = AsyncMock()
        backend.start.side_effect = RuntimeError("failed to start")
        app = server.create_app(self.settings, backend=backend)
        with self.assertRaisesRegex(RuntimeError, "failed to start"):
            async with app.router.lifespan_context(app):
                self.fail("backend did not start")
        backend.close.assert_awaited_once()

    async def test_injected_backend_capacity_cancellation_and_errors(self):
        backend = AsyncMock()
        entered = asyncio.Event()

        async def blocked(*args):
            entered.set()
            await asyncio.Event().wait()

        backend.request.side_effect = blocked
        app = server.create_app(self.settings, backend=backend)
        request = app.state.upstream.request
        args = (t.ListToolsRequest(method="tools/list"), t.ListToolsResult)
        async with app.router.lifespan_context(app):
            first = asyncio.create_task(request(*args))
            await asyncio.wait_for(entered.wait(), 1)
            with self.assertRaises(UpstreamUnavailable) as busy:
                await request(*args)
            self.assertEqual(busy.exception.code, "backend_busy")
            backend.request.assert_awaited_once_with(*args)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            backend.request.side_effect = [TimeoutError(), ToolFailure("disabled", "tool_disabled"),
                                           RuntimeError("private"), "ok"]
            for reason in ("backend_timeout", "tool_disabled", "backend_transport_failure"):
                with self.assertRaises(ToolFailure) as error:
                    await request(*args)
                self.assertEqual(error.exception.details.get("reason", error.exception.code), reason)
                self.assertNotIn("private", str(error.exception))
            self.assertEqual(await request(*args), "ok")
            self.assertEqual(backend.request.await_count, 5)
