"""Agent-oriented schemas, bounded results and simple extraction operations.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from __future__ import annotations

import base64
import copy
from contextvars import ContextVar
from io import BytesIO
import json
import logging
import re
import time
import uuid
from urllib.parse import urljoin, urlsplit

import anyio
from bs4 import BeautifulSoup
from jsonschema import Draft202012Validator, ValidationError
from mcp import McpError, types as t
from pypdf import PdfReader
import soupsieve

from .content_store import ContentStore
from .content_cleanup import block_markdown, clean_markdown
from .documents import bm25_context, document_view
from .page_fetch import (CACHE_PROPERTY, WAIT_PROPERTIES, cache_report, crawl_arguments, first_page, is_pdf_url, page_markdown,
                         pop_cache_mode, pop_wait_options, wait_failure)
from .tool_errors import BackendToolFailure, ToolFailure, argument_failure

LOGGER = logging.getLogger("crawl4ai_http.operations")
REQUEST_META = ContextVar("request_meta", default=None)
WEBMUX_CORRELATION_META_KEY = "webmux.moukaeritai.work/correlation_id"
CORRELATION_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def safe_webmux_correlation_id(meta):
    if not isinstance(meta, dict):
        meta = getattr(meta, "model_extra", None)
    if not isinstance(meta, dict):
        return None
    value = meta.get(WEBMUX_CORRELATION_META_KEY)
    return value if isinstance(value, str) and CORRELATION_ID_PATTERN.fullmatch(value) else None


def safe_log_token(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
        return None
    return value
KNOWN_TOOLS = {"md", "html", "ask", "crawl", "pdf", "screenshot", "execute_js"}
READ_ONLY_TOOLS = (KNOWN_TOOLS - {"execute_js"}) | {
    "read_document", "extract_by_selector", "extract_json",
}
LOCAL_READ_TOOLS = {"ask", "read_document"}
VIEW_PROPERTIES = {
    "chunk_size": {"type": "integer", "minimum": 1, "maximum": 20000, "default": 10000,
                   "description": "Maximum Unicode characters per response; use read_document for the rest."},
    "offset": {"type": "integer", "minimum": 0, "default": 0},
    "mode": {"type": "string", "enum": ["content", "outline"], "default": "content"},
    "section_id": {"type": "string", "description": "Section ID obtained from an outline."},
    "heading_offset": {"type": "integer", "minimum": 0, "default": 0},
    "heading_limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
}
RETENTION_DESCRIPTION = " Saved document IDs have no automatic expiry or eviction and survive service restarts while storage is retained; expires_at is null."
PAGE_CACHE_DESCRIPTION = (" Page cache: by default (cache_mode=bypass) the live page is fetched and the page cache is neither read nor written;"
                          " pass cache_mode=enabled or read_only to reuse a cached copy, or write_only to refresh it."
                          " The response reports cache_mode and cache_status (hit or fetched).")
ARRAY_EXTRACTION_EXAMPLE = {
    "type": "array", "x-selector": "table tr:has(td)",
    "items": {"type": "object", "properties": {
        "title": {"type": "string", "x-selector": "td:first-of-type"},
        "url": {"type": "string", "x-selector": "a", "x-attribute": "href"},
    }, "required": ["title"]},
}


def prune_schema(value):
    if isinstance(value, list):
        return [prune_schema(v) for v in value]
    if not isinstance(value, dict):
        return value
    result = {k: prune_schema(v) for k, v in value.items()}
    if "properties" in result:
        removed = {k for k, v in result["properties"].items()
                   if v.get("deprecated") or "REMOVED in" in v.get("description", "")}
        result["properties"] = {k: v for k, v in result["properties"].items() if k not in removed}
        if "required" in result:
            result["required"] = [k for k in result["required"] if k not in removed]
        result.setdefault("additionalProperties", False)
    return result


def annotate_tool_effects(tool):
    if tool.name in READ_ONLY_TOOLS:
        hints = {"readOnlyHint": True, "destructiveHint": False,
                 "openWorldHint": tool.name not in LOCAL_READ_TOOLS}
        if tool.name == "read_document":
            explanation = "Read-only: reads a saved document without modifying its contents."
        elif tool.name == "ask":
            explanation = "Read-only retrieval: does not modify bundled documentation or source code. May save an internal result snapshot."
        elif tool.name in ("pdf", "screenshot"):
            explanation = "Read-only retrieval: does not modify source websites or user data. Always fetches the live page (the page cache is not used) and saves the generated artifact."
        else:
            explanation = "Read-only retrieval: does not modify source websites or user data. Saves the result as a document snapshot; writes the page cache only when cache_mode (or crawler_config.cache_mode for crawl) allows it."
    elif tool.name == "execute_js":
        hints = {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}
        explanation = "Executes caller-supplied JavaScript and may modify remote data."
    else:
        # Preserve unknown tools rather than assuming future tools are read-only.
        return tool
    annotations = tool.annotations or t.ToolAnnotations()
    tool.annotations = annotations.model_copy(deep=True, update=hints)
    tool.description = explanation + " " + (tool.description or "")
    if tool.name in READ_ONLY_TOOLS - {"pdf", "screenshot"}:
        tool.description += RETENTION_DESCRIPTION
    return tool


def extra_tool(name, description, properties, required):
    return annotate_tool_effects(t.Tool(
        name=name, description=description,
        inputSchema={"type": "object", "properties": properties, "required": required,
                     "additionalProperties": False}, outputSchema={"type": "object"},
    ))


def new_tools():
    return [
        extra_tool("read_document", "Read a stored document without fetching its URL again. Content uses Unicode character offsets. mode=outline lists H1-H3 with section IDs; section_id reads one section. Follow next_offset until has_more=false. If document_not_found is returned, repeat the original retrieval request; the URL cannot be reconstructed from the ID alone.",
                   {"document_id": {"type": "string"}, **VIEW_PROPERTIES}, ["document_id"]),
        extra_tool("extract_by_selector", "Fetch a rendered page and extract CSS-matched elements. Returns text by default or a named attribute. Use attributes=[\"text\",\"href\"] for title/absolute-URL pairs in one fetch. Optional CSS wait_for_selector and delay_seconds support dynamic content. Results are paginated; large results are stored for read_document. No model credentials required." + PAGE_CACHE_DESCRIPTION,
                   {"url": {"type": "string"}, "css_selector": {"type": "string", "minLength": 1},
                    "attribute": {"type": "string"}, "include_html": {"type": "boolean", "default": False},
                    "output_format": {"type": "string", "enum": ["text", "markdown"], "default": "text",
                                      "description": "markdown preserves headings, links and tables in each selected block. Cannot combine with attributes, attribute or include_html=true."},
                    "strip_tracking_urls": {"type": "boolean", "default": False,
                                            "description": "Opt-in URL cleanup for output_format=markdown. Retains readable labels and product URLs; unlinks recognized advertising redirects."},
                    "attributes": {"type": "array", "minItems": 1, "maxItems": 10, "uniqueItems": True,
                                   "items": {"type": "string", "maxLength": 64, "pattern": "^[A-Za-z_:][A-Za-z0-9_.:-]*$"},
                                   "description": "Return dictionaries, e.g. [text, href], from the same elements in one fetch. text means readable text; missing attributes are null. href/src are resolved using the final page URL and HTML base. Cannot combine with attribute or include_html=true."},
                    **copy.deepcopy(WAIT_PROPERTIES),
                    "cache_mode": copy.deepcopy(CACHE_PROPERTY),
                    "scope": {"type": "string", "enum": ["all", "main"], "default": "all",
                              "description": "DOM scope: 'all' (default) searches the whole document; 'main' prioritizes article/main/[role='main'] content to reduce nav/footer noise."},
                    "skip_empty": {"type": "boolean", "default": False,
                                   "description": "Exclude elements whose extracted text/attribute is empty before pagination."},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}}, ["url", "css_selector"]),
        extra_tool("extract_json", "Extract structured data using JSON Schema with CSS annotations. Put x-selector on the array schema to select repeated rows, and field selectors inside items. Example: " + json.dumps(ARRAY_EXTRACTION_EXAMPLE, separators=(",", ":")) + ". Header-only rows are excluded; missing optional fields are omitted. x-attribute selects an attribute (href/src are resolved against the page URL). Output is validated against the schema. No LLM call is made." + PAGE_CACHE_DESCRIPTION,
                   {"url": {"type": "string"}, "json_schema": {"type": "object"},
                    **copy.deepcopy(WAIT_PROPERTIES),
                    "cache_mode": copy.deepcopy(CACHE_PROPERTY),
                    "skip_empty_items": {"type": "boolean", "default": False,
                                         "description": "For array schemas, drop empty objects or items whose extracted fields are all empty before validating."},
                    "base_selector": {"type": "string", "default": "body"}}, ["url", "json_schema"]),
    ]


def tool_schema(tool):
    result = tool.model_copy(deep=True)
    if tool.name not in KNOWN_TOOLS:
        return result
    schema = prune_schema(copy.deepcopy(tool.inputSchema))
    props = schema.setdefault("properties", {})
    if tool.name == "md":
        for old, new in [("f", "filter_type"), ("q", "query"), ("c", "cache_revision")]:
            if old in props:
                props[new] = props.pop(old)
        props.update(copy.deepcopy(VIEW_PROPERTIES))
        props.update(copy.deepcopy(WAIT_PROPERTIES))
        props["cache_mode"] = copy.deepcopy(CACHE_PROPERTY)
        if "cache_revision" in props:
            props["cache_revision"] = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": "0",
                "description": "Legacy page-cache control; prefer cache_mode. \"0\" (default) means no legacy override. "
                               "\"1\" reuses a cached copy (like cache_mode=enabled) and any other value refetches and "
                               "overwrites the cached copy (like write_only); both skip HTTP status verification "
                               "(status_code=null). Ignored when waiting; cannot be combined with cache_mode."}
        props["strip_tracking_urls"] = {"type": "boolean", "default": False,
            "description": "Opt-in: simplify known tracking parameters and ad redirect links while preserving content/product identifiers and recognized signed URLs. Original snapshot ID and cleanup counts are returned."}
        props.update({
            "score_ratio": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.3,
                            "description": "BM25: retain matches scoring at least this fraction of the best score."},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10,
                            "description": "BM25: maximum matching paragraphs before adding neighbors."},
            "context_paragraphs": {"type": "integer", "minimum": 0, "maximum": 5, "default": 1},
        })
        result.description = "Fetch Markdown with bounded output. Default returns at most 10000 Unicode characters plus document_id and next_offset. Use mode=outline for H1-H3, read_document for more, or section_id for a section. BM25 matches full paragraphs and includes configurable neighbors. Optional CSS wait_for_selector and delay_seconds support raw/fit/bm25 only and always fetch the live page; wait_timeout_ms requires a selector; llm with waiting is rejected." + PAGE_CACHE_DESCRIPTION + " cache_revision is a legacy alternative; prefer cache_mode."
    elif tool.name == "html":
        props.update({key: copy.deepcopy(VIEW_PROPERTIES[key]) for key in ("chunk_size", "offset")})
        props["cache_mode"] = copy.deepcopy(CACHE_PROPERTY)
        result.description = "Fetch processed HTML with bounded output. Continue using document_id and read_document; use extract_by_selector or extract_json for structured extraction." + PAGE_CACHE_DESCRIPTION
    elif tool.name == "crawl":
        props["output_format"] = {"type": "string", "enum": ["full", "markdown"], "default": "full",
                                  "description": "Output format: 'full' (default) returns full crawl rows; 'markdown' omits raw HTML and returns compact per-URL Markdown plus document_id."}
        props["filter_type"] = {"type": "string", "enum": ["fit", "raw"], "default": "fit",
                                "description": "Markdown filter when output_format='markdown': 'fit' (default) or 'raw'."}
        result.description = ("Fetch rendered pages from one or more URLs and return structured crawl results. Browser and crawler configuration are subject to backend restrictions. This deployment rejects caller-supplied JavaScript and disables hook actions."
                              " Page cache: crawler_config.cache_mode defaults to \"bypass\" (live fetch, no cache read or write);"
                              " set \"enabled\", \"read_only\" or \"write_only\" to use the page cache. Each result row includes"
                              " cache_status (\"hit\" when served from the cache, otherwise \"miss\") and cached_at for hits;"
                              " cached rows have status_code=null.")
    elif tool.name == "ask":
        schema = {"type": "object", "additionalProperties": False, "properties": {
            "query": {"type": "string"}, "context_type": {"type": "string", "enum": ["doc", "code", "all"], "default": "doc"},
            "score_ratio": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5},
            **{key: copy.deepcopy(VIEW_PROPERTIES[key]) for key in ("chunk_size", "offset")}}}
        result.description = "Search bundled Crawl4AI documentation or source context (not the web). Returns a bounded stored document. Use query to reduce output and read_document for continuation. No model credentials required."
    elif tool.name in ("pdf", "screenshot"):
        props["include_base64"] = {"type": "boolean", "default": False,
                                   "description": "Explicit opt-in only: include raw Base64 as well as artifact metadata."}
        result.description = ("Generate a PDF" if tool.name == "pdf" else "Capture a PNG screenshot") + \
            ". Always fetches the live page (the page cache is not used). Returns a protected download_url, artifact_id, MIME, size and SHA-256; PDF includes page_count. Binary data is not embedded unless include_base64=true. Treat the download URL as private."
    result.inputSchema = schema
    if tool.name in KNOWN_TOOLS:
        result.outputSchema = {"type": "object"}
    return annotate_tool_effects(result)


def unpack(result):
    if len(result.content) != 1 or result.content[0].type != "text":
        return None
    value = result.content[0].text
    for _ in range(2):
        if not isinstance(value, str):
            break
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            break
    return value


def _row_http_status(row: dict):
    for key in ("redirected_status_code", "status_code"):
        status = row.get(key)
        if type(status) is int and 100 <= status <= 599:
            return status
    return None


def _row_failure(row: dict) -> BackendToolFailure | None:
    status = _row_http_status(row)
    error_message = row.get("error_message")
    blocked_reason = None
    stats = row.get("crawl_stats")
    if isinstance(stats, dict) and isinstance(stats.get("proxies_used"), list) and stats["proxies_used"]:
        last_proxy = stats["proxies_used"][-1]
        if isinstance(last_proxy, dict) and last_proxy.get("blocked") is True:
            blocked_reason = last_proxy.get("reason") or "Blocked by target or proxy policy"
            if status is None and type(last_proxy.get("status_code")) is int and 400 <= last_proxy["status_code"] <= 599:
                status = last_proxy["status_code"]
    error_status = status if status is not None and 400 <= status <= 599 else None
    if row.get("success") is False:
        detail = error_message or blocked_reason or (f"HTTP {error_status}" if error_status else None)
        return BackendToolFailure(error_status if error_status is not None else "crawl_failed", detail)
    if error_status is not None:
        detail = error_message or blocked_reason or f"HTTP {error_status}"
        return BackendToolFailure(error_status, detail)
    if blocked_reason is not None:
        return BackendToolFailure("target_blocked", error_message or blocked_reason)
    return None


def check_result(result):
    value = unpack(result)
    if result.isError:
        raise BackendToolFailure("backend_error", value)
    if isinstance(value, dict):
        if value.get("error"):
            code = value["error"]
            if type(code) is not int or not 400 <= code <= 599:
                code = "backend_error"
            raise BackendToolFailure(code, value.get("detail"))
        if (failure := _row_failure(value)) is not None:
            raise failure
        results = value.get("results")
        if isinstance(results, list):
            failures = [(index, _row_failure(row)) for index, row in enumerate(results) if isinstance(row, dict)]
            failed = [(index, err) for index, err in failures if err is not None]
            if failed:
                if len(results) == 1 or len(failed) == len(failures):
                    raise failed[0][1]
                for index, err in failed:
                    row = results[index]
                    row["success"] = False
                    if not row.get("error_message"):
                        row["error_message"] = str(err)
                    row["error"] = {"code": err.code, "message": str(err), **err.details}
                value["partial_failure"] = True
                value["succeeded_count"] = len(failures) - len(failed)
                value["failed_count"] = len(failed)
    return value


def json_result(value: dict, *, error=False):
    return t.CallToolResult(content=[t.TextContent(type="text", text=json.dumps(value, ensure_ascii=False))],
                            structuredContent=value, isError=error)


def normalize_arguments(name, arguments):
    args = copy.deepcopy(arguments)
    if name == "md":
        for old, new in [("f", "filter_type"), ("q", "query"), ("c", "cache_revision")]:
            if old in args:
                if new in args and args[new] != args[old]:
                    raise ToolFailure(f"Conflicting arguments: {old} and {new}.")
                args[new] = args.pop(old)
    return args


class AgentService:
    def __init__(self, upstream, store: ContentStore, disabled_tools=("execute_js",), *, tool_catalog_ttl: float = 300.0):
        self.upstream = upstream
        self.store = store
        self.disabled_tools = set(disabled_tools)
        self._tool_catalog_ttl = tool_catalog_ttl
        self._tool_catalog: dict[str, t.Tool] | None = None
        self._tool_catalog_expires_at: float = 0.0
        self._tool_catalog_lock = anyio.Lock()

    async def _get_upstream_tools(self, *, force_refresh: bool = False) -> dict[str, t.Tool]:
        async with self._tool_catalog_lock:
            now = time.monotonic()
            if not force_refresh and self._tool_catalog is not None and now < self._tool_catalog_expires_at:
                return self._tool_catalog
            catalog = await self.upstream.request(t.ListToolsRequest(method="tools/list"), t.ListToolsResult)
            tools = {tool.name: tool_schema(tool) for tool in catalog.tools}
            if self._tool_catalog_ttl > 0:
                self._tool_catalog = tools
                self._tool_catalog_expires_at = time.monotonic() + self._tool_catalog_ttl
            return tools

    async def upstream_call(self, name, args):
        req = t.CallToolRequest(method="tools/call", params=t.CallToolRequestParams(name=name, arguments=args, _meta=REQUEST_META.get()))
        result = await self.upstream.request(req, t.CallToolResult)
        check_result(result)
        return result

    async def rendered_page(self, url, wait, *, markdown_filter=None, cache_mode=None):
        try:
            payload = check_result(await self.upstream_call("crawl", crawl_arguments(
                url, wait, markdown_filter=markdown_filter, cache_mode=cache_mode)))
        except ToolFailure as error:
            raise wait_failure(error, wait) from None
        return first_page(payload)

    async def list_tools(self, request):
        result = await self.upstream.request(request, t.ListToolsResult)
        result.tools = [tool_schema(tool) for tool in result.tools if tool.name not in self.disabled_tools]
        # Append local tools only on the terminal upstream page.
        if not result.nextCursor:
            result.tools.extend(new_tools())
        return result

    def bounded(self, value: dict, *, source_url=None):
        serialized = json.dumps(value, ensure_ascii=False)
        if len(serialized) <= 16000:
            return value
        identifier = self.store.put_document(serialized, kind="json", source_url=source_url)
        result = {**document_view(self.store, identifier),
                  "notice": "Complete JSON stored. content is a text chunk; reconstruct with read_document before parsing JSON."}
        for key in ("partial_failure", "succeeded_count", "failed_count"):
            if key in value:
                result[key] = value[key]
        return result

    async def call_tool(self, request):
        name = request.params.name
        started = time.monotonic()
        operation_id = uuid.uuid4().hex[:16]
        correlation_id = safe_webmux_correlation_id(request.params.meta)
        meta_token = REQUEST_META.set(request.params.meta)
        outcome = "error"
        code = None
        reason = None
        size = 0
        try:
            if name in self.disabled_tools:
                raise ToolFailure("This tool is disabled by the server configuration.", "tool_disabled")
            args = normalize_arguments(name, request.params.arguments or {})
            # Reuse native schemas, then apply only the documented facade changes.
            tools = {tool.name: tool for tool in new_tools()}
            if name not in tools:
                upstream_tools = await self._get_upstream_tools()
                if name not in upstream_tools:
                    upstream_tools = await self._get_upstream_tools(force_refresh=True)
                tools.update(upstream_tools)
            if name not in tools:
                raise ToolFailure("Unknown tool.", "unknown_tool")
            if name in KNOWN_TOOLS or name in {"read_document", "extract_by_selector", "extract_json"}:
                try:
                    Draft202012Validator(tools[name].inputSchema).validate(args)
                except ValidationError as error:
                    raise argument_failure(error) from None
            result = await self.execute(name, args)
            if result.isError:
                code = "backend_error"
            else:
                outcome = "ok"
            size = len(result.model_dump_json())
            return result
        except McpError:
            code = "rpc_error"
            raise
        except (ToolFailure, ValueError) as error:
            code = getattr(error, "code", "invalid_arguments")
            details = dict(getattr(error, "details", {}))
            details.setdefault("retryable", False)
            reason = details.get("reason")
            result = json_result({"error": {"code": code, "message": str(error)[:1500], **details},
                                  "operation_id": operation_id}, error=True)
            size = len(result.model_dump_json())
            return result
        except Exception:
            code = "transport_error"
            raise
        finally:
            REQUEST_META.reset(meta_token)
            safe_name = name if re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) else "invalid_name"
            traffic = "correlated" if correlation_id else "unlabeled"
            LOGGER.info("tool_call operation_id=%s correlation_id=%s traffic=%s tool=%s status=%s error_code=%s reason=%s elapsed_ms=%.1f response_chars=%d",
                        operation_id, correlation_id or "-", traffic, safe_name, outcome,
                        safe_log_token(code), safe_log_token(reason), (time.monotonic()-started)*1000, size)

    async def execute(self, name, args):
        if name == "read_document":
            identifier = args.pop("document_id")
            return json_result(document_view(self.store, identifier, **args))
        if name in ("extract_by_selector", "extract_json"):
            return await self.extract(name, args)
        if name not in KNOWN_TOOLS:
            return await self.upstream.request(t.CallToolRequest(method="tools/call", params=t.CallToolRequestParams(
                name=name, arguments=args, _meta=REQUEST_META.get())), t.CallToolResult)
        view = {key: args.pop(key) for key in VIEW_PROPERTIES if key in args} if name in ("md", "html", "ask") else {}
        source_url = args.get("url")
        if name == "md":
            strip_tracking = args.pop("strip_tracking_urls", False)
            wait = pop_wait_options(args)
            filtering = args.pop("filter_type", "fit")
            query = args.pop("query", None)
            revision = args.pop("cache_revision", "0")
            selection = {"score_ratio": args.pop("score_ratio", 0.3), "max_results": args.pop("max_results", 10),
                         "context_paragraphs": args.pop("context_paragraphs", 1)}
            if filtering == "bm25" and (not isinstance(query, str) or not query.strip()):
                raise ToolFailure("BM25 requires a non-empty query.")
            if wait is not None and filtering not in {"raw", "fit", "bm25"}:
                raise ToolFailure("Waiting supports filter_type raw, fit or bm25; llm with waiting is not supported.",
                                  details={"parameter_path": ["filter_type"]})
            cache_mode = pop_cache_mode(args, wait)
            if cache_mode is not None and wait is None and revision != "0":
                raise ToolFailure("cache_mode and cache_revision cannot be combined; use cache_mode only.",
                                  details={"parameter_path": ["cache_mode"]})
            if cache_mode is not None and filtering not in {"raw", "fit", "bm25"}:
                raise ToolFailure("cache_mode supports filter_type raw, fit or bm25.",
                                  details={"parameter_path": ["cache_mode"]})
            status_code = None
            if (wait is not None
                    or (is_pdf_url(source_url) and filtering in {"raw", "fit", "bm25"})
                    or (filtering in {"raw", "fit", "bm25"} and revision == "0")):
                row = await self.rendered_page(source_url, wait, markdown_filter="raw" if filtering == "bm25" else filtering,
                                               cache_mode=cache_mode)
                text = page_markdown(row, filtering)
                status_code = _row_http_status(row)
                cache = cache_report(row, cache_mode, wait)
            else:
                payload = check_result(await self.upstream_call("md", {**args, "f": "raw" if filtering == "bm25" else filtering,
                                                                           "q": query, "c": revision}))
                if not isinstance(payload, dict) or not isinstance(payload.get("markdown"), str):
                    raise ToolFailure("Backend returned no Markdown.", "invalid_backend_result")
                text = payload["markdown"]
                status_code = _row_http_status(payload)
                # The legacy endpoint does not report whether its cache was hit.
                cache = {"cache_mode": "enabled" if revision == "1" else "write_only",
                         "cache_status": "unknown", "cache_revision": revision}
            metadata = {
                "filter_type": filtering,
                "status_code": status_code,
                "http_status_verified": status_code is not None,
                **cache,
            }
            if strip_tracking:
                metadata["original_document_id"] = self.store.put_document(text, kind="markdown", source_url=source_url)
                text, metadata["cleanup"] = clean_markdown(text)
            if wait is not None:
                metadata.update(wait=wait, cache_read=False)
            if filtering == "bm25":
                text, details = bm25_context(text, query, **selection)
                metadata.update(details)
            identifier = self.store.put_document(text, kind="markdown", source_url=source_url)
            return json_result({**document_view(self.store, identifier, **view), **metadata})
        if name in ("pdf", "screenshot"):
            include = args.pop("include_base64", False)
            payload = check_result(await self.upstream_call(name, args))
            field = "pdf" if name == "pdf" else "screenshot"
            encoded = payload.get(field) if isinstance(payload, dict) else None
            if not isinstance(encoded, str) or len(encoded) > 140_000_000:
                raise ToolFailure("Backend returned an invalid or oversized artifact.", "invalid_backend_result")
            try:
                binary = base64.b64decode(encoded, validate=True)
            except ValueError:
                raise ToolFailure("Backend artifact is not valid Base64.", "invalid_backend_result") from None
            metadata = {}
            if name == "pdf":
                try:
                    metadata["page_count"] = len(PdfReader(BytesIO(binary)).pages)
                except Exception:
                    raise ToolFailure("Backend returned an invalid PDF.", "invalid_backend_result") from None
            elif binary.startswith(b"\x89PNG\r\n\x1a\n") and len(binary) >= 24:
                metadata.update({"width": int.from_bytes(binary[16:20], "big"), "height": int.from_bytes(binary[20:24], "big")})
            artifact = self.store.put_artifact(binary, mime_type="application/pdf" if name == "pdf" else "image/png",
                                               filename="page.pdf" if name == "pdf" else "screenshot.png", metadata=metadata)
            if include:
                artifact["base64"] = encoded
            return json_result(artifact)
        if name == "ask":
            args.setdefault("context_type", "doc")
            args.setdefault("max_results", 5)
        if name == "html":
            if is_pdf_url(source_url):
                raise ToolFailure(
                    "The target URL is a PDF, not an HTML page; use md to extract its text.",
                    "unsupported_media_type",
                    details={"reason": "unsupported_media_type", "media_type": "application/pdf"},
                )
            cache_mode = pop_cache_mode(args, None)
            if cache_mode not in (None, "bypass"):
                # Only the crawl path can read or write the page cache.
                from crawl4ai.utils import preprocess_html_for_schema
                row = await self.rendered_page(source_url, None, cache_mode=cache_mode)
                if not isinstance(row.get("html"), str):
                    raise ToolFailure("Backend returned no HTML.", "invalid_backend_result")
                identifier = self.store.put_document(preprocess_html_for_schema(row["html"]), kind="html", source_url=source_url)
                status_code = _row_http_status(row)
                return json_result({**document_view(self.store, identifier, **view), "status_code": status_code,
                                    "http_status_verified": status_code is not None, **cache_report(row, cache_mode, None)})
        crawl_output_format = args.pop("output_format", "full") if name == "crawl" else "full"
        crawl_filter_type = args.pop("filter_type", "fit") if name == "crawl" else "fit"
        if name == "crawl":
            if crawl_output_format not in {"full", "markdown"}:
                raise ToolFailure("output_format must be 'full' or 'markdown'.",
                                  details={"parameter_path": ["output_format"]})
            if crawl_filter_type not in {"fit", "raw"}:
                raise ToolFailure("filter_type must be 'fit' or 'raw' for crawl.",
                                  details={"parameter_path": ["filter_type"]})
        result = await self.upstream_call(name, args)
        payload = check_result(result)
        if name == "crawl" and crawl_output_format == "markdown" and isinstance(payload, dict):
            compact_rows = []
            for row in payload.get("results", []):
                if not isinstance(row, dict):
                    continue
                row_url = row.get("redirected_url") or row.get("url")
                item = {
                    "url": row.get("url") or row_url,
                    "success": bool(row.get("success", True)),
                    "status_code": _row_http_status(row),
                    "cache_status": row.get("cache_status"),
                    "cached_at": row.get("cached_at"),
                }
                failure = _row_failure(row)
                if failure is not None:
                    item["success"] = False
                    item["error"] = {"code": failure.code, "message": str(failure)}
                else:
                    try:
                        md_text = page_markdown(row, crawl_filter_type)
                    except ToolFailure as exc:
                        item["success"] = False
                        item["error"] = {"code": exc.code, "message": str(exc)}
                    else:
                        item["document_id"] = self.store.put_document(md_text, kind="markdown", source_url=row_url)
                        item["markdown"] = md_text
                compact_rows.append(item)
            return json_result({"output_format": "markdown", "filter_type": crawl_filter_type, "results": compact_rows})
        if name in ("html", "ask"):
            text = payload.get("html") if name == "html" and isinstance(payload, dict) else json.dumps(payload, ensure_ascii=False, indent=2)
            if not isinstance(text, str):
                raise ToolFailure("Backend returned no HTML.", "invalid_backend_result")
            identifier = self.store.put_document(text, kind="html" if name == "html" else "documentation", source_url=source_url)
            view_payload = document_view(self.store, identifier, **view)
            if name == "html":
                status_code = _row_http_status(payload) if isinstance(payload, dict) else None
                view_payload.update(status_code=status_code, http_status_verified=status_code is not None,
                                    cache_mode="bypass", cache_status="fetched")
            return json_result(view_payload)
        if isinstance(payload, dict):
            return json_result(self.bounded(payload, source_url=source_url))
        return result

    async def extract(self, name, args):
        wait = pop_wait_options(args)
        cache_mode = pop_cache_mode(args, wait)
        markdown = args.get("output_format") == "markdown"
        if markdown and ("attributes" in args or "attribute" in args or args.get("include_html")):
            raise ToolFailure("output_format=markdown cannot be combined with attributes, attribute or include_html=true.",
                              details={"parameter_path": ["output_format"]})
        if args.get("strip_tracking_urls") and not markdown:
            raise ToolFailure("strip_tracking_urls requires output_format=markdown for selector extraction.",
                              details={"parameter_path": ["strip_tracking_urls"]})
        if "attributes" in args and ("attribute" in args or args.get("include_html")):
            raise ToolFailure("attributes cannot be combined with attribute or include_html=true.",
                              details={"parameter_path": ["attributes"]})
        # Reject invalid extraction instructions before fetching a page.
        try:
            if name == "extract_json":
                validate_extraction_schema(args["json_schema"])
                soupsieve.compile(args.get("base_selector", "body"))
            else:
                soupsieve.compile(args["css_selector"])
        except ToolFailure:
            raise
        except Exception:
            raise ToolFailure("Invalid CSS selector.") from None
        row = await self.rendered_page(args["url"], wait, cache_mode=cache_mode)
        html = row.get("html")
        if not isinstance(html, str):
            raise ToolFailure("Backend returned no rendered HTML.", "invalid_backend_result") from None
        soup = BeautifulSoup(html, "html.parser")
        base_url = row.get("redirected_url") or row.get("url") or args["url"]
        base = soup.find("base", href=True)
        if base:
            try:
                candidate = urljoin(base_url, base["href"])
                if urlsplit(candidate).scheme in {"http", "https"}:
                    base_url = candidate
            except ValueError:
                pass  # Malformed page metadata must not prevent extraction.
        try:
            if name == "extract_by_selector":
                scope = args.get("scope", "all")
                if scope not in ("all", "main"):
                    raise ToolFailure("scope must be 'all' or 'main'.", details={"parameter_path": ["scope"]})
                search_root = soup
                if scope == "main":
                    search_root = soup.select_one("article, main, [role='main']") or soup
                matches = search_root.select(args["css_selector"])
                offset, limit = args.get("offset", 0), args.get("limit", 20)
                def value(node):
                    if markdown:
                        text = block_markdown(node, base_url)
                        return clean_markdown(text)[0] if args.get("strip_tracking_urls") else text
                    if "attributes" in args:
                        fields = {}
                        for key in args["attributes"]:
                            val = node.get_text(" ", strip=True) if key == "text" else node.get(key.lower())
                            if key.lower() in {"href", "src"} and isinstance(val, str):
                                try:
                                    val = urljoin(base_url, val)
                                except ValueError:
                                    pass
                            fields[key] = val
                        return fields
                    if args.get("attribute"):
                        val = node.get(args["attribute"])
                        if args["attribute"].lower() in {"href", "src"} and isinstance(val, str):
                            try:
                                val = urljoin(base_url, val)
                            except ValueError:
                                pass
                        return val
                    return str(node) if args.get("include_html") else node.get_text(" ", strip=True)
                all_items = [value(node) for node in matches]
                if args.get("skip_empty"):
                    all_items = [
                        item for item in all_items
                        if not _is_empty_extracted(item)
                        and not (isinstance(item, dict) and "text" in item and not str(item.get("text") or "").strip())
                    ]
                if offset > len(all_items):
                    raise ToolFailure("offset exceeds the number of matching elements.")
                items = all_items[offset:offset+limit]
                next_offset = offset+len(items)
                result = {"items": items, "total_matches": len(all_items), "offset": offset,
                          "next_offset": next_offset if next_offset < len(all_items) else None}
                if markdown:
                    result["output_format"] = "markdown"
            else:
                schema = args["json_schema"]
                validate_extraction_schema(schema)
                root = soup.select_one(args.get("base_selector", "body"))
                if root is None:
                    raise ToolFailure("base_selector matched no element.")
                data = extract_schema(root, schema, schema, base_url=base_url,
                                      skip_empty_items=bool(args.get("skip_empty_items", False)))
                try:
                    Draft202012Validator(schema).validate(data)
                except ValidationError as error:
                    loc = ".".join(map(str, error.absolute_path)) or "<root>"
                    raise ToolFailure(f"Extracted data does not satisfy JSON Schema at {loc}: {error.message}") from None
                result = {"data": data}
        except ToolFailure:
            raise
        except Exception:
            raise ToolFailure("Invalid selector or extraction schema.") from None
        status_code = _row_http_status(row)
        result.update(status_code=status_code, http_status_verified=status_code is not None)
        result.update(cache_report(row, cache_mode, wait))
        if wait is not None:
            result.update(wait=wait, cache_read=False)
        return json_result(self.bounded(result, source_url=args["url"]))


def validate_extraction_schema(schema):
    if len(json.dumps(schema)) > 32000:
        raise ToolFailure("Extraction schema is too large.")
    def visit(value, depth=0):
        if depth > 16:
            raise ToolFailure("Extraction schema is too deeply nested.")
        if isinstance(value, dict):
            if any(key in value for key in ("$dynamicRef", "$recursiveRef", "$id")):
                raise ToolFailure("Dynamic references and external schema identifiers are not supported.")
            if "$ref" in value and (not isinstance(value["$ref"],str) or not value["$ref"].startswith("#/")):
                raise ToolFailure("Only local JSON Schema references are allowed.")
            if "x-selector" in value:
                try:
                    soupsieve.compile(value["x-selector"])
                except Exception:
                    raise ToolFailure("Invalid x-selector in extraction schema.") from None
            for item in value.values(): visit(item, depth+1)
        elif isinstance(value, list):
            for item in value: visit(item, depth+1)
    visit(schema)
    try:
        Draft202012Validator.check_schema(schema)
    except Exception:
        raise ToolFailure("Invalid JSON Schema.") from None


def _is_empty_extracted(value):
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, dict):
        return not value or all(_is_empty_extracted(v) for v in value.values())
    if isinstance(value, list):
        return not value or all(_is_empty_extracted(v) for v in value)
    return False


def extract_schema(node, schema, root_schema, depth=0, *, base_url=None, skip_empty_items=False):
    if depth > 12:
        raise ToolFailure("Extraction schema recursion is too deep.")
    if "$ref" in schema:
        target = root_schema
        for key in schema["$ref"][2:].split("/"):
            target = target[key.replace("~1", "/").replace("~0", "~")]
        return extract_schema(node, target, root_schema, depth+1, base_url=base_url, skip_empty_items=skip_empty_items)
    kind = schema.get("type", "string")
    selector = schema.get("x-selector")
    if kind == "array":
        matches = node.select(selector) if selector else [node]
        items = [extract_schema(item, schema.get("items", {}), root_schema, depth+1,
                                base_url=base_url, skip_empty_items=skip_empty_items) for item in matches]
        if skip_empty_items:
            req_fields = []
            if isinstance(schema.get("items"), dict):
                req_fields = schema["items"].get("required") or []
            filtered = []
            for item in items:
                if _is_empty_extracted(item):
                    continue
                if req_fields and isinstance(item, dict):
                    if any(k not in item or _is_empty_extracted(item[k]) for k in req_fields):
                        continue
                filtered.append(item)
            items = filtered
        return items
    if selector:
        node = node.select_one(selector)
        if node is None:
            return None
    if kind == "object":
        result = {}
        for key, child in schema.get("properties", {}).items():
            value = extract_schema(node, child, root_schema, depth+1,
                                   base_url=base_url, skip_empty_items=skip_empty_items)
            if value is not None:
                result[key] = value
        return result
    attr = schema.get("x-attribute")
    value = node.get(attr) if attr else node.get_text(" ", strip=True)
    if value is None:
        return None
    if attr and attr.lower() in {"href", "src"} and isinstance(value, str) and base_url:
        try:
            value = urljoin(base_url, value)
        except ValueError:
            pass
    if kind in ("number", "integer"):
        return int(value.replace(",", "")) if kind == "integer" else float(value.replace(",", ""))
    if kind == "boolean":
        if value.lower() not in ("true", "false", "1", "0"):
            raise ToolFailure("Boolean extraction expects true/false or 1/0.")
        return value.lower() in ("true", "1")
    return value
