"""Pin Requests' PDF connections while retaining SDK redirect and peer checks.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from urllib.parse import urlsplit

from requests import Session
from requests.adapters import HTTPAdapter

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
    @staticmethod
    def Session():
        # Earlier Requests versions cannot apply the connection hook. Never
        # fall back to a direct hostname dial on such an installation.
        if not hasattr(HTTPAdapter, "build_connection_pool_key_attributes"):
            raise RuntimeError("PDF pinning requires a newer Requests")
        session = Session()
        session.trust_env = False  # no ambient proxies, .netrc or CA override
        session.mount("http://", _PinnedAdapter())
        session.mount("https://", _PinnedAdapter())
        return session


class PinnedPDF(PDFContentScrapingStrategy):
    def _get_pdf_path(self, url, check=None):
        # The SDK otherwise treats non-HTTP input (including raw:) as a path.
        if not url.startswith(("https://", "http://")):
            raise broker.EgressBlocked()
        return super()._get_pdf_path(url, check)

    def _fetch_with_redirect_checks(self, requests, url):
        # Retain v0.9.6's per-hop URL and connected-peer validators, cookie jar,
        # manual redirect loop, streaming download and resource limits.
        return super()._fetch_with_redirect_checks(_PinnedRequests, url)
