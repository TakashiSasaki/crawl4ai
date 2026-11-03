"""Streamable HTTP facade for the existing authenticated Crawl4AI MCP/SSE service.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
import logging
import math
import os
from pathlib import Path
import stat
from typing import Any
from urllib.parse import urlsplit

import anyio
from mcp import ClientSession, McpError, types as t
from mcp.client.sse import sse_client
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route
import uvicorn

from version import UPSTREAM_VERSION, version

LOGGER = logging.getLogger("crawl4ai_http")
PUBLIC_HOST = "crawl4ai.moukaeritai.work"


@dataclass(frozen=True)
class Settings:
    upstream_sse_url: str = "http://127.0.0.1:11235/mcp/sse"
    auth_file: Path = Path("/home/ubuntu/crawl4ai-service/.mcp-authorization")
    call_timeout: float = 120
    connect_timeout: float = 10
    max_concurrency: int = 4
    queue_timeout: float = 5
    port: int = 8784

    def __post_init__(self) -> None:
        url = urlsplit(self.upstream_sse_url)
        if (url.scheme not in ("http", "https")
                or url.hostname not in ("127.0.0.1", "::1", "localhost")
                or url.username or url.password or url.query or url.fragment
                or not url.path.endswith("/sse")):
            raise ValueError("The upstream MCP/SSE URL must be a loopback URL without credentials.")
        for value in (self.call_timeout, self.connect_timeout, self.queue_timeout):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("Timeouts must be positive and finite.")
        if self.max_concurrency < 1 or not 1 <= self.port <= 65535:
            raise ValueError("Invalid concurrency or port.")

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            upstream_sse_url=os.environ.get("CRAWL4AI_UPSTREAM_SSE_URL", cls.upstream_sse_url),
            auth_file=Path(os.environ.get("CRAWL4AI_AUTH_FILE", str(cls.auth_file))),
            call_timeout=float(os.environ.get("CRAWL4AI_CALL_TIMEOUT", "120")),
            connect_timeout=float(os.environ.get("CRAWL4AI_CONNECT_TIMEOUT", "10")),
            max_concurrency=int(os.environ.get("CRAWL4AI_MAX_CONCURRENCY", "4")),
            queue_timeout=float(os.environ.get("CRAWL4AI_QUEUE_TIMEOUT", "5")),
            port=int(os.environ.get("CRAWL4AI_HTTP_PORT", "8784")),
        )


def read_authorization(path: Path) -> str:
    mode = path.stat().st_mode
    if not stat.S_ISREG(mode) or mode & 0o077:
        raise ValueError("The authorization file must be a private regular file (mode 0600).")
    value = path.read_text().strip()
    if not value.startswith("Bearer ") or not value[7:].strip() or "\n" in value or "\r" in value:
        raise ValueError("The authorization file must contain one Bearer header value.")
    return value


def leaf_errors(error: Exception) -> list[BaseException]:
    if isinstance(error, BaseExceptionGroup):
        return [leaf for child in error.exceptions for leaf in leaf_errors(child)]
    return [error]


class UpstreamUnavailable(Exception):
    """A deliberately redacted transport error, safe to return to MCP clients."""


class Upstream:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.limiter = anyio.CapacityLimiter(settings.max_concurrency)

    async def request(self, request: Any, result_type: type[Any]) -> Any:
        # A fresh SSE session per operation isolates concurrent callers and
        # recovers on the next request after backend disconnects. Never replay
        # a tools/call automatically: a tool may have external side effects.
        try:
            with anyio.fail_after(self.settings.queue_timeout):
                await self.limiter.acquire()
        except TimeoutError:
            raise UpstreamUnavailable("Crawl4AI is busy; try again later.") from None
        try:
            with anyio.fail_after(self.settings.call_timeout):
                header = read_authorization(self.settings.auth_file)
                async with sse_client(
                    self.settings.upstream_sse_url,
                    headers={"Authorization": header},
                    timeout=self.settings.connect_timeout,
                    sse_read_timeout=self.settings.call_timeout,
                ) as streams:
                    async with ClientSession(
                        *streams,
                        read_timeout_seconds=timedelta(seconds=self.settings.call_timeout),
                        client_info=t.Implementation(name="crawl4ai-http-adapter", version=version()),
                    ) as session:
                        await session.initialize()
                        # Low-level inbound request models retain the original
                        # JSON-RPC envelope as extra fields. The upstream session
                        # assigns its own IDs; forwarding id/jsonrpc duplicates
                        # that envelope in the SDK's request constructor.
                        payload = request.model_dump(by_alias=True, exclude_none=True)
                        payload.pop("id", None)
                        payload.pop("jsonrpc", None)
                        return await session.send_request(t.ClientRequest.model_validate(payload), result_type)
        except Exception as error:
            errors = leaf_errors(error)
            rpc_errors = [e for e in errors if isinstance(e, McpError)]
            if len(errors) == 1 and rpc_errors:
                raise rpc_errors[0] from None
            LOGGER.warning("Upstream MCP operation failed (%s)", type(error).__name__)
            raise UpstreamUnavailable("Crawl4AI is temporarily unavailable; try again later.") from None
        finally:
            self.limiter.release()


def create_app(settings: Settings | None = None) -> Starlette:
    settings = settings or Settings.from_env()
    read_authorization(settings.auth_file)
    build_version = version()
    upstream = Upstream(settings)
    server = Server(
        name="Crawl4AI HTTP Adapter", version=build_version,
        instructions="Use the Crawl4AI tools to retrieve web pages. Tool definitions and results come from the existing Crawl4AI service.",
        website_url=f"https://{PUBLIC_HOST}/",
    )

    # The public low-level handler registry retains exact MCP request parameters
    # (including cursor and _meta) and result models, without regenerating tool
    # schemas or converting rich content into strings.
    def handler_for(result_type: type[Any]):
        async def forward(request: Any) -> t.ServerResult:
            try:
                result = await upstream.request(request, result_type)
            except UpstreamUnavailable as error:
                if result_type is t.CallToolResult:
                    result = t.CallToolResult(
                        isError=True, content=[t.TextContent(type="text", text=str(error))],
                    )
                else:
                    raise McpError(t.ErrorData(code=t.INTERNAL_ERROR, message=str(error))) from None
            return t.ServerResult(result)
        return forward

    for request_type, result_type in (
        (t.ListToolsRequest, t.ListToolsResult),
        (t.CallToolRequest, t.CallToolResult),
        (t.ListResourcesRequest, t.ListResourcesResult),
        (t.ListResourceTemplatesRequest, t.ListResourceTemplatesResult),
        (t.ReadResourceRequest, t.ReadResourceResult),
    ):
        server.request_handlers[request_type] = handler_for(result_type)

    manager = StreamableHTTPSessionManager(
        app=server, stateless=True, json_response=True,
        security_settings=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[f"127.0.0.1:{settings.port}", f"localhost:{settings.port}", PUBLIC_HOST, f"{PUBLIC_HOST}:443"],
            allowed_origins=[f"https://{PUBLIC_HOST}", f"http://127.0.0.1:{settings.port}", f"http://localhost:{settings.port}"],
        ),
    )

    class MCPRoute:
        async def __call__(self, scope, receive, send):
            await manager.handle_request(scope, receive, send)

    @asynccontextmanager
    async def lifespan(app: Starlette):
        async with manager.run():
            yield

    async def health(request: Request):
        return JSONResponse(
            {"status": "ok", "version": build_version, "upstream_version": UPSTREAM_VERSION,
             "transport": "streamable-http", "upstream_transport": "sse"},
            headers={"Cache-Control": "no-store"},
        )

    async def index(request: Request):
        return PlainTextResponse(
            f"Crawl4AI MCP\nEndpoint: https://{PUBLIC_HOST}/mcp\nTransport: Streamable HTTP\n",
            headers={"Cache-Control": "no-store"},
        )

    app = Starlette(
        routes=[Route("/", index), Route("/healthz", health),
                Route("/mcp", MCPRoute(), methods=["GET", "POST", "DELETE"])],
        lifespan=lifespan,
    )
    app.state.upstream = upstream
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # The SDK may include upstream URLs or upstream response bodies in errors.
    # Our own warning above records only the exception class.
    logging.getLogger("mcp.client.sse").setLevel(logging.CRITICAL)
    settings = Settings.from_env()
    app = create_app(settings)
    LOGGER.info("Crawl4AI HTTP Adapter %s listening on 127.0.0.1:%s", version(), settings.port)
    uvicorn.run(app, host="127.0.0.1", port=settings.port, access_log=False,
                proxy_headers=False, log_level="info")


if __name__ == "__main__":
    main()
