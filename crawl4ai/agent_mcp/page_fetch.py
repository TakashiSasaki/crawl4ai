"""Restricted rendered-page wait options for the existing Crawl4AI backend.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re
from urllib.parse import unquote, urlsplit

import soupsieve

from .tool_errors import BackendToolFailure, ToolFailure


CACHE_MODES = ("bypass", "enabled", "read_only", "write_only")
CACHE_PROPERTY = {
    "type": "string", "enum": list(CACHE_MODES), "default": "bypass",
    "description": (
        "Page cache use. bypass (default): always fetch the live page; the page cache is neither read nor written. "
        "enabled: return the cached copy if one exists (no network fetch), otherwise fetch and store it. "
        "read_only: return the cached copy if one exists, otherwise fetch without storing. "
        "write_only: always fetch the live page and refresh the cached copy. "
        "Cached copies have no expiry and do not retain the HTTP status, so a cache hit reports status_code=null. "
        "The response reports cache_mode, cache_status (hit or fetched) and cached_at for hits."
    ),
}

WAIT_PROPERTIES = {
    "wait_for_selector": {"type": "string", "minLength": 1, "maxLength": 1000,
                          "description": "Wait for a visible element matching this CSS selector. JavaScript is not accepted. Always fetches the live page; unless cache_mode=bypass is given, the result also refreshes the page cache (write_only). Cannot be combined with cache_mode enabled or read_only."},
    "wait_timeout_ms": {"type": "integer", "minimum": 1, "maximum": 30000, "default": 10000,
                        "description": "CSS wait timeout in milliseconds; requires wait_for_selector."},
    "delay_seconds": {"type": "number", "minimum": 0, "maximum": 10, "default": 0,
                      "description": "Additional delay in seconds before capturing rendered content; at most 10. For raw: HTML also supply wait_for_selector."},
}


def pop_wait_options(arguments):
    supplied = {key: arguments.pop(key) for key in WAIT_PROPERTIES if key in arguments}
    selector = supplied.get("wait_for_selector")
    if "wait_timeout_ms" in supplied and selector is None:
        raise ToolFailure("wait_timeout_ms requires wait_for_selector.", details={"parameter_path": ["wait_timeout_ms"]})
    if selector is not None:
        selector = selector.strip()
        try:
            if not selector:
                raise ValueError()
            soupsieve.compile(selector)
        except Exception:
            raise ToolFailure("Invalid wait_for_selector: use a non-empty CSS selector, not JavaScript.",
                              details={"parameter_path": ["wait_for_selector"]}) from None
    delay = supplied.get("delay_seconds", 0)
    if not math.isfinite(delay):
        raise ToolFailure("delay_seconds must be a finite number.", details={"parameter_path": ["delay_seconds"]})
    if selector is None and delay == 0:
        return None
    return {"selector": selector, "timeout_ms": supplied.get("wait_timeout_ms", 10000), "delay_seconds": delay}


def pop_cache_mode(arguments, wait):
    """Return the caller's explicit cache_mode, or None when it was omitted."""
    mode = arguments.pop("cache_mode", None)
    if mode is not None and mode not in CACHE_MODES:
        raise ToolFailure("cache_mode must be one of: " + ", ".join(CACHE_MODES) + ".",
                          details={"parameter_path": ["cache_mode"]})
    if wait is not None and mode in ("enabled", "read_only"):
        raise ToolFailure("cache_mode=enabled or read_only cannot be combined with wait_for_selector or delay_seconds; "
                          "waiting requires the live page. Use cache_mode=write_only or bypass.",
                          details={"parameter_path": ["cache_mode"]})
    return mode


def effective_cache_mode(mode, wait):
    if mode is not None:
        return mode
    # Waiting has always refreshed the page cache; other fetches bypass it.
    return "write_only" if wait is not None else "bypass"


def cache_report(row, mode, wait):
    """Describe how the page cache served this request."""
    effective = effective_cache_mode(mode, wait)
    status = row.get("cache_status") if isinstance(row, dict) else None
    hit = isinstance(status, str) and status.startswith("hit")
    report = {"cache_mode": effective, "cache_status": "hit" if hit else "fetched"}
    if hit:
        cached_at = row.get("cached_at")
        if isinstance(cached_at, (int, float)) and math.isfinite(cached_at):
            report["cached_at"] = datetime.fromtimestamp(cached_at, timezone.utc).isoformat()
        else:
            report["cached_at"] = None
    return report


def is_pdf_url(url):
    """Treat a .pdf path suffix as a routing hint; the PDF parser validates the body."""
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return False
    try:
        path = unquote(urlsplit(url).path)
    except ValueError:
        return False
    return path.casefold().endswith(".pdf")


def crawl_arguments(url, wait, *, markdown_filter=None, cache_mode=None):
    if wait is not None and wait["selector"] is None and url.startswith("raw:"):
        # v0.9.5 otherwise takes the raw HTML shortcut and ignores browser delay.
        raise ToolFailure("For raw: HTML, delay_seconds requires wait_for_selector to enable rendered-page waiting.",
                          details={"parameter_path": ["delay_seconds"]})
    args = {"urls": [url]}
    params = {}
    if wait is not None:
        # Do not let cached, pre-hydration HTML satisfy a request for fresh DOM.
        # WRITE_ONLY persists the new result without evicting facade snapshots.
        params.update(cache_mode={"type": "CacheMode", "params": cache_mode or "write_only"}, page_timeout=60000,
                      delay_before_return_html=wait["delay_seconds"])
        if wait["selector"] is not None:
            params.update(wait_for="css:" + wait["selector"], wait_for_timeout=wait["timeout_ms"])
    elif cache_mode not in (None, "bypass"):
        # BYPASS is the SDK default for CrawlerRunConfig; only send other modes.
        params.update(cache_mode={"type": "CacheMode", "params": cache_mode})
    if markdown_filter is not None:
        generator = {}
        if markdown_filter == "fit":
            # Match the installed v0.9.5 /md handler's defaults exactly.
            generator["content_filter"] = {"type": "PruningContentFilterLXML", "params": {}}
        strategy = "PDFContentScrapingStrategy" if is_pdf_url(url) else "LXMLWebScrapingStrategy"
        params.update(markdown_generator={"type": "DefaultMarkdownGenerator", "params": generator},
                      scraping_strategy={"type": strategy, "params": {}})
    if params:
        args["crawler_config"] = {"type": "CrawlerRunConfig", "params": params}
    return args


def wait_failure(error, wait):
    if wait is None or wait["selector"] is None:
        return error
    message = error.backend_detail if isinstance(error, BackendToolFailure) else str(error)
    if "Wait condition failed:" in message and re.search(r"Timeout after [\d.]+ms waiting for selector", message):
        return ToolFailure("wait_for_selector was not satisfied before wait_timeout_ms. "
                           "Check the CSS selector or increase the timeout within its limit.", "wait_timeout",
                           details={"parameter_path": ["wait_for_selector"], "wait_timeout_ms": wait["timeout_ms"]})
    if "Invalid CSS selector:" in message:
        return ToolFailure("The backend could not evaluate wait_for_selector. Use a supported CSS selector.",
                           details={"parameter_path": ["wait_for_selector"]})
    return error


def first_page(payload):
    try:
        row = payload["results"][0]
        if not isinstance(row, dict):
            raise TypeError()
        return row
    except (KeyError, IndexError, TypeError):
        raise ToolFailure("Backend returned no rendered page.", "invalid_backend_result") from None


def page_markdown(row, filtering):
    markdown = row.get("markdown")
    if isinstance(markdown, str) and filtering != "fit":
        return markdown
    field = "fit_markdown" if filtering == "fit" else "raw_markdown"
    if not isinstance(markdown, dict) or not isinstance(markdown.get(field), str):
        raise ToolFailure("Backend returned no requested Markdown representation.", "invalid_backend_result")
    return markdown[field]
