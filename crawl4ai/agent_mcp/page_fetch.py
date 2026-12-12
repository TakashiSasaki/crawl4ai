"""Restricted rendered-page wait options for the existing Crawl4AI backend.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from __future__ import annotations

import math
import re

import soupsieve

from .tool_errors import BackendToolFailure, ToolFailure


WAIT_PROPERTIES = {
    "wait_for_selector": {"type": "string", "minLength": 1, "maxLength": 1000,
                          "description": "Wait for a visible element matching this CSS selector. JavaScript is not accepted. Forces a fresh fetch with cache writes retained."},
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


def crawl_arguments(url, wait, *, markdown_filter=None):
    if wait is not None and wait["selector"] is None and url.startswith("raw:"):
        # v0.9.5 otherwise takes the raw HTML shortcut and ignores browser delay.
        raise ToolFailure("For raw: HTML, delay_seconds requires wait_for_selector to enable rendered-page waiting.",
                          details={"parameter_path": ["delay_seconds"]})
    args = {"urls": [url]}
    params = {}
    if wait is not None:
        # Do not let cached, pre-hydration HTML satisfy a request for fresh DOM.
        # WRITE_ONLY persists the new result without evicting facade snapshots.
        params.update(cache_mode={"type": "CacheMode", "params": "write_only"}, page_timeout=60000,
                      delay_before_return_html=wait["delay_seconds"])
        if wait["selector"] is not None:
            params.update(wait_for="css:" + wait["selector"], wait_for_timeout=wait["timeout_ms"])
    if markdown_filter is not None:
        generator = {}
        if markdown_filter == "fit":
            # Match the installed v0.9.5 /md handler's defaults exactly.
            generator["content_filter"] = {"type": "PruningContentFilterLXML", "params": {}}
        params.update(markdown_generator={"type": "DefaultMarkdownGenerator", "params": generator},
                      scraping_strategy={"type": "LXMLWebScrapingStrategy", "params": {}})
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
