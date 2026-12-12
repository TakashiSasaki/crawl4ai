"""Opt-in research Markdown cleanup and HTML block conversion.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from __future__ import annotations

from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from markdownify import markdownify
import mistune
from mistune.renderers.markdown import MarkdownRenderer

AMAZON_DOMAINS = ("amazon.co.jp", "amazon.com", "amazon.co.uk", "amazon.de", "amazon.fr",
                  "amazon.it", "amazon.es", "amazon.ca", "amazon.com.au", "amazon.in")
AD_DOMAINS = ("amazon-adsystem.com", "doubleclick.net", "googleadservices.com")
TRACKING_KEYS = {"gclid", "dclid", "fbclid", "msclkid", "mc_cid", "mc_eid"}
SIGNED_KEYS = {"signature", "sig", "x-amz-signature", "x-goog-signature", "policy", "key-pair-id",
               "token", "access_token", "auth"}
AMAZON_KEYS = {"tag", "ref", "ref_", "linkcode", "camp", "creative", "creativeasin"}


def domain_matches(host, suffixes):
    return any(host == domain or host.endswith("." + domain) for domain in suffixes)


def clean_url(url, depth=0):
    """Return None for an ad link without a trustworthy embedded destination."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            return url
        query = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=1000)
    except ValueError:
        return url
    if any(key.lower() in SIGNED_KEYS for key, _ in query):
        return url
    amazon = domain_matches(parsed.hostname.lower(), AMAZON_DOMAINS)
    advertising = domain_matches(parsed.hostname.lower(), AD_DOMAINS) or (
        amazon and (parsed.path.startswith(("/sspa/click", "/gp/slredirect/")) or (
            parsed.hostname.split(".")[0].startswith("aax-") and parsed.path.startswith("/x/c/"))))
    if advertising:
        if depth < 2:
            for key, value in query:
                if key.lower() not in {"url", "u", "redirect", "redirect_url", "adurl"}:
                    continue
                for _ in range(2):
                    if value.startswith(("http://", "https://", "/")): break
                    value = unquote(value)
                target = urljoin(url, value) if value.startswith("/") else value
                try:
                    destination = urlsplit(target)
                    if destination.scheme in {"http", "https"} and destination.hostname and not destination.username and not destination.password:
                        cleaned = clean_url(target, depth + 1)
                        if cleaned is not None and cleaned != url: return cleaned
                except ValueError:
                    pass
        return None
    def tracking(key):
        key = key.lower()
        return key.startswith("utm_") or key in TRACKING_KEYS or (amazon and (
            key in AMAZON_KEYS or key.startswith(("pd_rd_", "pf_rd_"))))
    kept = [(key, value) for key, value in query if not tracking(key)]
    if len(kept) == len(query): return url
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(kept), parsed.fragment))


class ResearchMarkdownRenderer(MarkdownRenderer):
    def strikethrough(self, token, state):
        return "~~" + self.render_children(token, state) + "~~"

    def table(self, token, state):
        return self.render_children(token, state) + "\n"

    def table_head(self, token, state):
        separators = {None: "---", "left": ":---", "right": "---:", "center": ":---:"}
        cells = token["children"]
        return (self.table_row(token, state) + "| " + " | ".join(
            separators.get(cell.get("attrs", {}).get("align"), "---") for cell in cells) + " |\n")

    def table_body(self, token, state):
        return self.render_children(token, state)

    def table_row(self, token, state):
        return "| " + " | ".join(self.render_children(cell, state).strip().replace("|", "\\|")
                                  for cell in token["children"]) + " |\n"


def clean_markdown(text):
    parser = mistune.create_markdown(renderer=None, plugins=["table", "strikethrough", "url"])
    tokens, state = parser.parse(text)
    changed = unlinked = 0
    def visit(items):
        nonlocal changed, unlinked
        for index, token in enumerate(items):
            if "children" in token: visit(token["children"])
            if token["type"] not in {"link", "image"}: continue
            attrs = token.get("attrs", {})
            old = attrs.get("url", "")
            new = clean_url(old)
            if new == old: continue
            changed += 1
            if new is None:
                unlinked += 1
                children = token.get("children", [])
                if len(children) == 1 and children[0].get("raw") == old:
                    children = [{"type": "text", "raw": "[advertising link omitted]"}]
                items[index] = {"type": "text", "raw": ResearchMarkdownRenderer().render_tokens(children, state)}
            else:
                attrs["url"] = new
                children = token.get("children", [])
                if len(children) == 1 and children[0].get("raw") == old:
                    children[0]["raw"] = new
    visit(tokens)
    if changed:
        # Inline reference links too, so old definitions cannot retain huge URLs.
        def inline_references(items):
            for token in items:
                token.pop("label", None)
                if "children" in token: inline_references(token["children"])
        inline_references(tokens)
        state.env["ref_links"] = {}
        cleaned = ResearchMarkdownRenderer()(tokens, state)
    else:
        cleaned = text
    return cleaned, {"input_chars": len(text), "output_chars": len(cleaned),
                     "characters_saved": max(0, len(text)-len(cleaned)),
                     "tracking_urls_changed": changed, "advertising_links_unlinked": unlinked}


def block_markdown(node, base_url):
    fragment = BeautifulSoup(str(node), "html.parser")
    for element in fragment.select("script, style, noscript, template"):
        element.decompose()
    for element in fragment.find_all(True):
        for attribute in ("href", "src"):
            value = element.get(attribute)
            if isinstance(value, str):
                try: element[attribute] = urljoin(base_url, value)
                except ValueError: pass
    return markdownify(str(fragment), heading_style="ATX", table_infer_header=True).strip()
