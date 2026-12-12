"""Pin Requests' PDF connections while retaining SDK redirect and peer checks.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
import asyncio
from copy import copy
from threading import Event
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import anyio
from requests import Session as RequestsSession
from requests.adapters import HTTPAdapter
from urllib3.util import Timeout

from .. import egress_broker as broker
from ..processors.pdf import PDFContentScrapingStrategy


class _PinnedAdapter(HTTPAdapter):
    """Use a numeric pool destination and keep the origin for Host, SNI and TLS."""

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        if verify is not True or cert is not None:
            raise broker.EgressBlocked()
        host, tls = super().build_connection_pool_key_attributes(request, verify, cert)
        pin = broker.resolve_and_pin(request.url)
        request.headers["Host"] = urlsplit(request.url).netloc
        host.update(host=pin.ip, port=pin.port, scheme=pin.scheme)
        if pin.scheme == "https":
            tls.update(server_hostname=pin.host, assert_hostname=pin.host)
        return host, tls


class _PinnedRequests:
    class Session(RequestsSession):
        def __init__(self, remaining=None):
            super().__init__()
            self._remaining = remaining
            # Never fall back to a direct hostname dial on older Requests.
            if not hasattr(HTTPAdapter, "build_connection_pool_key_attributes"):
                raise RuntimeError("PDF pinning requires a newer Requests")
            self.trust_env = False  # no ambient proxies, .netrc or CA override
            self.mount("http://", _PinnedAdapter())
            self.mount("https://", _PinnedAdapter())

        def get(self, url, **kwargs):
            if self._remaining is not None:
                # Recompute after each hop's validators. The SDK otherwise
                # sets a fixed 20s connect timeout and restarts the read budget.
                connect, read = kwargs["timeout"]
                left = self._remaining()
                kwargs["timeout"] = Timeout(total=left, connect=min(connect, left),
                                            read=min(read, left))
            return super().get(url, **kwargs)


class PinnedPDF(PDFContentScrapingStrategy):
    _requests = _PinnedRequests
    _deadline = None

    async def ascrap(self, url, html, *, deadline=float("inf"), **kwargs):
        # Dispatcher URLs may share one strategy. The worker owns its processor,
        # temporary files and session, and never uses the crawler's logger.
        worker = copy(self)
        worker.pdf_processor = copy(self.pdf_processor)
        worker._temp_files = []
        worker.logger = None
        worker._deadline = min(deadline, time.monotonic() + self.max_pdf_seconds)
        worker._stop = Event()
        future = asyncio.get_running_loop().run_in_executor(None, worker._extract, url, html)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # Cancelling the future only abandons its result. Keep the page
            # permit until the parser's own pool and all PDF resources drain.
            worker._stop.set()
            with anyio.CancelScope(shield=True):
                while not future.done():
                    try:
                        await asyncio.wait([future])
                    except asyncio.CancelledError:
                        continue
                future.exception()  # Observe worker failure, preserve cancellation.
            raise

    def _remaining(self):
        left = self._deadline - time.monotonic()
        if self._stop.is_set() or left <= 0:
            raise TimeoutError("PDF extraction timeout")
        return left

    def _budget_check(self, url):
        # The SDK calls this check per download chunk and before each page.
        return self._remaining if self._deadline is not None else super()._budget_check(url)

    def _extract(self, url, html):
        self.max_pdf_seconds = self._remaining()
        with _PinnedRequests.Session(self._remaining) as session:
            self._requests = SimpleNamespace(Session=lambda: session)
            result = self.scrap(url, html)
            self._remaining()
            return result

    def _get_pdf_path(self, url, check=None):
        # The SDK otherwise treats non-HTTP input (including raw:) as a path.
        if not url.startswith(("https://", "http://")):
            raise broker.EgressBlocked()
        path = super()._get_pdf_path(url, check)
        # EOF can arrive after cancellation. Avoid opening the PDF reader
        # before the SDK reaches its first per-page budget check.
        try:
            if check:
                check()
        except Exception:
            self._discard_temp_file(path)
            raise
        return path

    def _fetch_with_redirect_checks(self, requests, url):
        # Retain v0.9.6's per-hop URL and connected-peer validators, cookie jar,
        # manual redirect loop, streaming download and resource limits.
        return super()._fetch_with_redirect_checks(self._requests, url)
