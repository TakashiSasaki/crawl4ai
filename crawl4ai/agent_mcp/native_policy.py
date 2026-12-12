"""Outbound policy for a dedicated native MCP process.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
import math
import threading
from urllib.parse import urlsplit

import soupsieve

from .. import egress_broker as broker, egress_policy
from ..async_configs import (
    BrowserConfig, CrawlerRunConfig, Provenance, UNTRUSTED_ALLOWED_TYPES,
    UNTRUSTED_FIELD_ALLOWLIST, UNTRUSTED_GLOBAL_FORBIDDEN_FIELDS,
    UntrustedConfigError, _enforce_untrusted,
)
from ..egress_proxy import PinningProxy
from ..processors import pdf
from .pdf_egress import PinnedPDF

# SDK hooks are process-wide. Refuse a second owner, including across loops.
_owner = threading.Lock()

# Only construct strategies in their intended slots. In particular, a model
# loader, browser, or second crawler is never data in a schema or options dict.
_BUILDERS = {
    "cache_mode": {"CacheMode"},
    "match_mode": {"MatchMode"},
    "markdown_generator": {"DefaultMarkdownGenerator"},
    "content_filter": {"PruningContentFilter", "PruningContentFilterLXML", "BM25ContentFilter"},
    "scraping_strategy": {"LXMLWebScrapingStrategy", "PDFContentScrapingStrategy"},
    "table_extraction": {"DefaultTableExtraction", "NoTableExtraction"},
    "chunking_strategy": {"RegexChunking"},
    "extraction_strategy": {
        "JsonCssExtractionStrategy", "JsonXPathExtractionStrategy",
        "JsonLxmlExtractionStrategy", "RegexExtractionStrategy",
    },
    "geolocation": {"GeolocationConfig"},
    "virtual_scroll_config": {"VirtualScrollConfig"},
}
_DENIED = UNTRUSTED_GLOBAL_FORBIDDEN_FIELDS | {
    "action", "actions", "hooks_config", "function", "expression", "logger",
    "user_agent", "user_agent_mode", "user_agent_generator_config", "headers",
    "proxy", "proxy_config", "url", "base_url", "url_validator", "method",
    "link_preview_config", "capture_network_requests", "capture_console_messages",
    "log_console", "accept_downloads", "stream",
}
_FLAGS = (
    "--proxy-bypass-list=<-loopback>",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-background-networking",
)


def _reject():
    raise UntrustedConfigError("Unsupported native crawl configuration")


def _check_tree(value, field=None, depth=0, *, data_only=False):
    """Reject non-JSON values and unexpected constructors *before* SDK loading."""
    if depth > 40:
        _reject()
    data_only = data_only or field in {"schema", "options"}
    if not data_only and field in _BUILDERS and value is not None:
        if field in {"cache_mode", "match_mode"} and type(value) is str:
            return
        if type(value) is not dict or set(value) != {"type", "params"}:
            _reject()
    if type(value) is list:
        for item in value:
            _check_tree(item, depth=depth + 1, data_only=data_only)
    elif type(value) is dict:
        if any(type(k) is not str or k in _DENIED for k in value):
            _reject()
        if "type" in value and ("params" in value or "value" in value):
            kind = value["type"]
            if kind == "dict" and set(value) == {"type", "value"}:
                if not data_only or type(value["value"]) is not dict:
                    _reject()
            elif (
                data_only or set(value) != {"type", "params"} or type(kind) is not str
                or kind not in _BUILDERS.get(field, ())
                or kind not in UNTRUSTED_ALLOWED_TYPES
                or type(value["params"]) is not (str if kind in {"CacheMode", "MatchMode"} else dict)
            ):
                _reject()
        for key, child in value.items():
            _check_tree(child, key, depth + 1, data_only=data_only)
    elif type(value) is float:
        if not math.isfinite(value):
            _reject()
    elif value is not None and type(value) not in (str, int, bool):
        _reject()


def _params(cls, raw):
    if cls.get_defaults():
        raise RuntimeError("Native host requires clean SDK defaults")
    if raw is None:
        return {}
    if type(raw) is not dict:
        _reject()
    if "type" in raw:
        if set(raw) != {"type", "params"} or raw["type"] != cls.__name__:
            _reject()
        raw = raw["params"]
    if type(raw) is not dict or not raw.keys() <= UNTRUSTED_FIELD_ALLOWLIST[cls.__name__]:
        _reject()
    _check_tree(raw)
    return raw.copy()


def _check_wait(params):
    wait = params.get("wait_for")
    if wait is None:
        return
    if type(wait) is not str or wait.strip().startswith(("js:", "()", "function")):
        _reject()
    selector = wait.strip().removeprefix("css:").strip()
    if not selector or len(selector) > 1000:
        _reject()
    try:
        soupsieve.compile(selector)
    except Exception:
        _reject()
    # smart_wait's unprefixed path can fall back to page JavaScript.
    params["wait_for"] = "css:" + selector


def _validate_destination(url):
    broker.resolve_and_pin(url)


def _validate_peer(ip):
    if broker.is_forbidden_ip(ip):
        raise broker.EgressBlocked()


class NativePolicy:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._resources = None
        self._url = None

    async def start(self) -> None:
        async with self._lock:
            if self._resources is not None:
                self._require_active()
                return
            async with AsyncExitStack() as stack:
                if not _owner.acquire(blocking=False):
                    raise RuntimeError("Native egress policy already in use")
                stack.callback(_owner.release)
                if (broker.ALLOW_INTERNAL or broker.ALLOW_INSECURE_TLS
                        or broker.get_egress_proxy() is not None or egress_policy.proxy_url() is not None
                        or pdf._url_validator is not None or pdf._peer_ip_validator is not None):
                    raise RuntimeError("Incompatible process egress settings")

                # Register shutdown first, even if bind or a later installer
                # fails. Stop live tunnels before clearing any SDK hook.
                proxy = PinningProxy(trust_env=False)
                stack.callback(broker.set_egress_proxy, None)
                stack.callback(egress_policy.set_egress_proxy, None)
                stack.callback(pdf.set_url_validator, None)
                stack.callback(pdf.set_peer_ip_validator, None)
                stack.push_async_callback(proxy.stop)
                url = await proxy.start()
                parsed = urlsplit(url)
                if not parsed.port or url != f"http://127.0.0.1:{parsed.port}":
                    raise RuntimeError("Expected a loopback pinning proxy")
                broker.set_egress_proxy(url)
                egress_policy.set_egress_proxy(url)
                pdf.set_url_validator(_validate_destination)
                pdf.set_peer_ip_validator(_validate_peer)
                self._url = url
                stack.callback(setattr, self, "_url", None)
                # Exercise mandatory pinning before admitting any requests.
                self.browser_config(None)
                self.run_config(None)
                self._resources = stack.pop_all()

    async def close(self) -> None:
        async with self._lock:
            if self._resources is not None:
                resources, self._resources = self._resources, None
                await resources.aclose()

    def _require_active(self):
        if (not self._url or broker.ALLOW_INTERNAL or broker.ALLOW_INSECURE_TLS
                or broker.get_egress_proxy() != self._url
                or egress_policy.proxy_url() != self._url
                or pdf._url_validator is not _validate_destination
                or pdf._peer_ip_validator is not _validate_peer):
            raise RuntimeError("Native egress protection unavailable")

    async def validate_url(self, url: str) -> None:
        self._require_active()
        if type(url) is str and url.startswith("raw:"):
            return  # Inline markup. Any rendered subrequests still use Chromium's proxy.
        if type(url) is not str or not url.startswith(("http://", "https://")):
            raise ValueError("URL blocked")
        try:
            await asyncio.to_thread(broker.resolve_and_pin, url)
        except broker.EgressBlocked:
            raise ValueError("URL blocked") from None
        self._require_active()

    def browser_config(self, raw: dict | None) -> BrowserConfig:
        self._require_active()
        params = _params(BrowserConfig, raw)
        if (params.get("browser_type", "chromium") != "chromium"
                or params.get("headless", True) is not True):
            _reject()
        viewport = params.pop("viewport", None)
        if viewport is not None:
            if type(viewport) is not dict or not viewport.keys() <= {"width", "height"}:
                _reject()
            params.update({"viewport_" + k: v for k, v in viewport.items()})
        for key in ("viewport_width", "viewport_height"):
            if key in params and type(params[key]) is not int:
                _reject()
        for key in ("enable_stealth", "java_script_enabled", "light_mode", "text_mode"):
            if key in params and type(params[key]) is not bool:
                _reject()
        scale = params.get("device_scale_factor", 1)
        if type(scale) not in (int, float) or not 0 < scale <= 4:
            _reject()
        cfg = BrowserConfig.load(params, provenance=Provenance.UNTRUSTED)
        broker.enforce_egress(cfg)
        if (cfg.ignore_https_errors or cfg.proxy or not cfg.proxy_config
                or cfg.proxy_config.server != self._url or cfg.use_managed_browser):
            raise RuntimeError("Unsafe native browser configuration")
        cfg.extra_args = list(_FLAGS)
        return cfg

    def run_config(self, raw: dict | None) -> CrawlerRunConfig:
        self._require_active()
        params = _params(CrawlerRunConfig, raw)
        _check_wait(params)
        scraping = params.get("scraping_strategy")
        pinned_pdf = None
        if scraping and scraping["type"] == "PDFContentScrapingStrategy":
            # Use the SDK's exact field checks and resource ceilings, substituting
            # only the trusted download transport for the normal constructor.
            params.pop("scraping_strategy")
            options = _enforce_untrusted(scraping["type"], scraping["params"].copy())
            pinned_pdf = PinnedPDF(url_validator=_validate_destination, **options)
        cfg = CrawlerRunConfig.load(params, provenance=Provenance.UNTRUSTED)
        if pinned_pdf is not None:
            cfg.scraping_strategy = pinned_pdf
        return cfg
