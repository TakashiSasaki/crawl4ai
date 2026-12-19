"""In-process equivalent of the seven tools in deploy/docker/mcp_bridge.py.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from __future__ import annotations

import asyncio
import base64
from copy import copy
from datetime import date
from importlib.resources import files
import json
import re
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote

import anyio
from jsonschema import Draft202012Validator
from mcp import types as t
from mcp.shared.exceptions import McpError
import psutil

from .. import AsyncLogger, AsyncWebCrawler, CacheMode, CrawlResult, RateLimiter, SemaphoreDispatcher
from ..async_database import async_db_manager
from ..models import CrawlResultContainer
from ..processors.pdf import PDFContentScrapingStrategy, PDFCrawlerStrategy
from ..utils import preprocess_html_for_schema
from . import native_ask
from .native_policy import NativePolicy
from .pdf_egress import PinnedPDF
from .page_fetch import is_pdf_url
from .tool_errors import BackendToolFailure, UpstreamUnavailable


# Public v0.9.6 tools/list snapshot. AgentService prunes deprecated parameters,
# supplies aliases, and hides execute_js. Never use this as a dispatch table.
_CATALOG = t.ListToolsResult.model_validate_json(
    files(__package__).joinpath("data", "catalog.json").read_bytes()
)
_VALIDATORS = {tool.name: Draft202012Validator(tool.inputSchema) for tool in _CATALOG.tools}


def _json_default(value):
    # PDF document metadata and SDK dispatch timings can contain datetimes.
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("Unsupported SDK value")


def _text(value, *, error=False):
    return t.CallToolResult(isError=error, content=[
        t.TextContent(type="text", text=json.dumps(
            value, ensure_ascii=False, allow_nan=False, default=_json_default))
    ])


def _error(status, detail):
    # The bridge returned the HTTP response body as a string inside a normal
    # MCP result. AgentService.check_result recognizes this nested detail.
    return _text({"error": status, "detail": json.dumps({"detail": detail})})


def _unavailable(reason):
    busy = reason == "queue_timeout"
    return UpstreamUnavailable(
        "Crawl4AI is busy; try again later." if busy else
        "Crawl4AI is temporarily unavailable; try again later.",
        "backend_busy" if busy else "backend_unavailable",
        details={"reason": reason, "retryable": True, "retry_after_seconds": 5},
    )


def _safe_diagnostic(message):
    """Keep classifier signals, never SDK source excerpts, file paths or arguments."""
    if not isinstance(message, str):
        return "Crawl failed"
    message = message[:8192]
    if "Wait condition failed:" in message:
        timeout = re.search(r"Timeout after [\d.]+ms waiting for selector", message)
        if timeout:
            return "Wait condition failed: " + timeout.group()
    if "Invalid CSS selector:" in message:
        return "Invalid CSS selector:"
    if "No matching configuration found for URL" in message:
        return "No matching configuration found for URL"
    failure = BackendToolFailure("crawl_failed", message)
    reason = failure.details["reason"]
    if reason == "target_challenge":
        return "Anti-bot challenge"
    if reason == "navigation_failed":
        return "Navigation failed"
    if reason == "target_timeout":
        return "Target timeout"
    if reason == "target_access_denied":
        return "Access denied"
    if "status_code" in failure.details:
        return f"HTTP {failure.details['status_code']}"
    return str(failure)


def _row(result):
    # CrawlResult.model_dump includes the private Markdown result. A JSON-mode
    # dump would try to UTF-8 decode the PDF before we can encode it.
    if isinstance(result, (CrawlResult, CrawlResultContainer)):
        # v0.9.6 has a deprecated property as the default of this legacy field.
        row = result.model_dump(exclude={"fit_html"} - result.model_fields_set)
    else:
        row = result.model_dump() if hasattr(result, "model_dump") else dict(result)
    if isinstance(row.get("pdf"), bytes):
        row["pdf"] = base64.b64encode(row["pdf"]).decode("ascii")
    if not isinstance(row.get("fit_html"), str):
        row["fit_html"] = None
    for obj in (row, row.get("dispatch_result")):
        if obj and obj.get("error_message"):
            obj["error_message"] = _safe_diagnostic(obj["error_message"])
    for attempt in (row.get("crawl_stats") or {}).get("proxies_used", []):
        attempt["proxy"] = None
        if attempt.get("reason"):
            attempt["reason"] = _safe_diagnostic(attempt["reason"])
    return row


def _markdown_config(args):
    mode = args.get("f", "fit")
    generator = {}
    if mode != "raw":
        generator["content_filter"] = (
            {"type": "BM25ContentFilter", "params": {"user_query": args.get("q") or ""}}
            if mode == "bm25" else {"type": "PruningContentFilterLXML", "params": {}}
        )
    return {
        "cache_mode": "enabled" if args.get("c") == "1" else "write_only",
        "markdown_generator": {"type": "DefaultMarkdownGenerator", "params": generator},
        "scraping_strategy": {"type": "LXMLWebScrapingStrategy", "params": {}},
    }


async def _finish(cleanup):
    """Defer even repeated Task.cancel() until the owned cleanup has finished."""
    with anyio.CancelScope(shield=True):
        task = asyncio.create_task(cleanup)
        cancelled = None
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as exc:
                cancelled = exc
        task.result()
        if cancelled is not None:
            raise cancelled


async def _cached_hit(url, config):
    """Serve a verified SDK cache hit without launching Chromium."""
    if (
        not isinstance(url, str)
        or not url.startswith(("http://", "https://"))
        or config.cache_mode not in (CacheMode.ENABLED, CacheMode.READ_ONLY)
        or config.screenshot
        or config.pdf
        or config.check_cache_freshness
        or config.js_code
        or config.wait_for
        or config.extraction_strategy is not None
        or config.prefetch
    ):
        return None
    cached = await async_db_manager.aget_cached_url(url)
    if not cached or not cached.success or not cached.html:
        return None
    cached.cache_status = "hit"
    cached.redirected_url = cached.redirected_url or url
    gen = getattr(config, "markdown_generator", None)
    if gen is not None and getattr(gen, "content_filter", None) is not None:
        md = cached.markdown
        if not (md is not None and getattr(md, "fit_markdown", None)):
            source_html = cached.cleaned_html or cached.html
            cached.markdown = await anyio.to_thread.run_sync(
                lambda: gen.generate_markdown(input_html=source_html, base_url=cached.redirected_url or url)
            )
    return _row(cached)


class _PDFWebCrawler(AsyncWebCrawler):
    """Bridge the SDK's synchronous scrap hook without moving the crawler off-loop."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Capture the request budget before the dispatcher creates asyncio tasks
        # outside the parent's AnyIO cancel scope.
        self._deadline = time.monotonic() + (anyio.current_effective_deadline() - anyio.current_time())

    async def aprocess_html(self, url, html, extracted_content, config, **kwargs):
        if not config.prefetch:
            strategy = config.scraping_strategy
            if not isinstance(strategy, PinnedPDF):
                raise ValueError("Expected protected PDF extraction")
            result = await strategy.ascrap(url, html, deadline=self._deadline)
            # Several URLs can share a config. Feed this result only to this
            # invocation of the SDK's normal Markdown and extraction pipeline.
            config = copy(config)
            config.scraping_strategy = SimpleNamespace(
                logger=self.logger, scrap=lambda *args, **params: result)
        return await super().aprocess_html(url, html, extracted_content, config, **kwargs)


class NativeBackend:
    def __init__(self, settings):
        self.settings = settings
        self.policy = NativePolicy()
        self._slots = anyio.CapacityLimiter(settings.max_concurrency)
        self._pages = asyncio.Semaphore(settings.max_concurrency)
        self._lifecycle = asyncio.Lock()
        self._idle = asyncio.Event()
        self._idle.set()
        self._started = False

    async def start(self):
        async with self._lifecycle:
            if not self._started:
                try:
                    await self.policy.start()
                except BaseException:
                    await _finish(self.policy.close())
                    raise
                self._started = True

    async def close(self):
        await _finish(self._shutdown())

    async def _shutdown(self):
        async with self._lifecycle:
            if self._started:
                self._started = False
                # Keep the egress policy installed until every crawler has closed.
                await self._idle.wait()
                try:
                    await async_db_manager.cleanup()
                finally:
                    await self.policy.close()

    async def request(self, request: Any, result_type: type[Any]) -> Any:
        if not self._started:
            raise _unavailable("backend_transport_failure")
        try:
            with anyio.fail_after(self.settings.queue_timeout):
                await self._slots.acquire()
        except TimeoutError:
            raise _unavailable("queue_timeout") from None
        try:
            if not self._started:
                raise _unavailable("backend_transport_failure")
            self._idle.clear()
            with anyio.fail_after(self.settings.call_timeout) as scope:
                if isinstance(request, t.ListToolsRequest):
                    return _CATALOG.model_copy(deep=True)
                if isinstance(request, t.ListResourcesRequest):
                    return t.ListResourcesResult(resources=[])
                if isinstance(request, t.ListResourceTemplatesRequest):
                    return t.ListResourceTemplatesResult(resourceTemplates=[])
                if isinstance(request, t.ReadResourceRequest):
                    # The old registered handler raised HTTPException inside MCP.
                    raise McpError(t.ErrorData(code=0, message="404: resource not found"))
                if isinstance(request, t.CallToolRequest):
                    result = await self._call(request.params.name, request.params.arguments or {})
                    # The deadline may have elapsed during shielded cleanup.
                    await anyio.lowlevel.checkpoint_if_cancelled()
                    if anyio.current_time() >= scope.deadline:
                        raise TimeoutError
                    return result
                raise McpError(t.ErrorData(code=t.METHOD_NOT_FOUND, message="Method not found"))
        except (McpError, UpstreamUnavailable):
            raise
        except TimeoutError:
            raise _unavailable("backend_timeout") from None
        except Exception:
            raise _unavailable("backend_transport_failure") from None
        finally:
            self._slots.release()
            if not self._slots.borrowed_tokens:
                self._idle.set()

    async def _call(self, name, args):
        if name not in _VALIDATORS:
            return _text("404: tool not found", error=True)
        if name == "execute_js":
            return _error(403, "execute_js endpoint is disabled.")
        if not _VALIDATORS[name].is_valid(args):
            return _text("Input validation error", error=True)
        if name == "ask":
            try:
                data = await anyio.to_thread.run_sync(lambda: native_ask.context(**args))
            except (TypeError, ValueError):
                return _error(422, "Invalid context options")
            # GET /ask returned response.text, then the bridge JSON encoded it.
            return _text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
        if name == "crawl":
            return await self._crawl(args)
        return await self._single(name, args)

    async def _single(self, name, args):
        original = args["url"]
        url = unquote(original) if name == "md" else original
        try:
            await self.policy.validate_url(url)
        except ValueError:
            return _error(400, "URL blocked")
        if name in ("pdf", "screenshot") and url.startswith("raw:"):
            return _error(400, "URL must start with http://, https://")
        if name == "md":
            if args.get("f") == "llm":
                return _error(400, "LLM provider is not configured")
            raw = _markdown_config(args)
        elif name == "screenshot":
            raw = {"screenshot": True, "screenshot_wait_for": args.get("screenshot_wait_for", 2),
                   "wait_for_images": args.get("wait_for_images", False)}
        elif name == "pdf":
            raw = {"pdf": True}
        else:
            raw = None
        try:
            browser = self.policy.browser_config({"headless": True, "text_mode": True})
            config = self.policy.run_config(raw)
        except (TypeError, ValueError):
            return _error(400, "Rejected configuration")
        rows = await self._run([url], browser, config)
        if not rows or not rows[0].get("success"):
            return _error(502 if name == "md" else 500,
                          rows[0].get("error_message") if rows else "Crawl failed")
        row = rows[0]
        # Unlike /crawl, the individual endpoint envelopes never verified
        # HTTP status. The facade owns artifact storage and download tokens.
        if name == "html":
            html = preprocess_html_for_schema(row["html"])
            out = {"html": html, "url": original, "success": True}
            if row.get("status_code") is not None:
                out["status_code"] = row["status_code"]
            if row.get("redirected_status_code") is not None:
                out["redirected_status_code"] = row["redirected_status_code"]
            return _text(out)
        if name == "md":
            mode = args.get("f", "fit")
            field = "raw_markdown" if mode == "raw" else "fit_markdown"
            return _text({"url": original, "filter": mode, "query": args.get("q"),
                          "cache": args.get("c", "0"), "success": True,
                          "markdown": (row.get("markdown") or {}).get(field)})
        encoded = row.get(name)
        if not encoded or (name == "screenshot" and not encoded.startswith("iVBORw0KGgo")):
            return _error(500, "Capture failed")
        return _text({"success": True, name: encoded})

    async def _crawl(self, args):
        started = time.monotonic()
        memory = psutil.Process().memory_info().rss
        if args.get("hooks") is not None:
            return _error(403, "Hooks are disabled.")
        try:
            browser = self.policy.browser_config(args.get("browser_config"))
            base = self.policy.run_config(args.get("crawler_config"))
            configs = [self.policy.run_config(c) for c in args.get("crawler_configs") or []]
        except (TypeError, ValueError):
            return _error(400, "Rejected configuration")
        strategies = [isinstance(c.scraping_strategy, PDFContentScrapingStrategy)
                      for c in configs or [base]]
        pdf = all(strategies)
        if any(strategies) and not pdf:
            return _error(400, "Cannot mix PDF and browser scraping strategies")

        urls, refused = [], []
        for url in args["urls"]:
            if not url.startswith(("http://", "https://", "raw:")) and "://" not in url:
                url = "https://" + url
            try:
                await self.policy.validate_url(url)
                if pdf and url.startswith("raw:"):
                    raise ValueError()
            except ValueError:
                refused.append(_row(CrawlResult(url=url, html="", success=False,
                                                error_message="URL blocked")))
            else:
                urls.append(url)
        if not urls:
            return _error(400, "URL blocked")
        if (len(urls) == 1 and not configs and is_pdf_url(urls[0])
                and not isinstance(base.scraping_strategy, PDFContentScrapingStrategy)):
            # Single-URL PDF reads use the existing pinned download/parser path.
            # The filename is only a routing hint; PinnedPDF and pypdf validate
            # the downloaded bytes under the normal redirect/resource limits.
            pdf_config = self.policy.run_config({"scraping_strategy": {
                "type": "PDFContentScrapingStrategy", "params": {}}})
            base.scraping_strategy = pdf_config.scraping_strategy
            pdf = True
        rows = await self._run(urls, browser, configs or base, pdf=pdf)
        end_memory = psutil.Process().memory_info().rss
        return _text({
            "success": True, "results": refused + rows,
            "server_processing_time_s": time.monotonic() - started,
            "server_memory_delta_mb": (end_memory - memory) / (1024 * 1024),
            "server_peak_memory_mb": max(memory, end_memory) / (1024 * 1024),
        })

    async def _run(self, urls, browser, config, *, pdf=False):
        # Each operation owns one browser. No cookie/context reuse between clients.
        for cfg in config if isinstance(config, list) else [config]:
            cfg.verbose = False
            cfg.max_retries = 0
        if not pdf and len(urls) == 1 and not isinstance(config, list):
            hit = await _cached_hit(urls[0], config)
            if hit is not None:
                return [hit]
        crawler_type = _PDFWebCrawler if pdf else AsyncWebCrawler
        crawler = crawler_type(config=browser, logger=AsyncLogger(verbose=False),
                               crawler_strategy=PDFCrawlerStrategy() if pdf else None)
        try:
            await crawler.start()
            if len(urls) > 1 or isinstance(config, list):
                results = await crawler.arun_many(
                    urls, config=config, dispatcher=_PageDispatcher(self._pages))
            else:
                async with self._pages:
                    results = await crawler.arun(url=urls[0], config=config)
            if not isinstance(results, (CrawlResultContainer, list)):
                results = [results]
            return [_row(result) for result in results]
        finally:
            # Shield from both the facade's cancel scope and direct Task.cancel().
            # Keep the slot and egress policy until the browser is actually closed.
            await _finish(crawler.close())


class _PageDispatcher(SemaphoreDispatcher):
    """Use the SDK's matching and failure rows with one page limit across batches."""

    def __init__(self, pages):
        super().__init__(rate_limiter=RateLimiter(base_delay=(1.0, 2.0)))
        self._pages = pages

    async def crawl_url(self, url, config, task_id, semaphore=None):
        return await super().crawl_url(url, config, task_id, self._pages)
