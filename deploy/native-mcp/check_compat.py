"""Check normal and historical SDK records and, inside check_rootfs, the owned HTTP fixture.

Run with the staged venv and CRAWL4_AI_BASE_DIRECTORY=STATE/sdk-base.
Use a new /compat-MARK path. The fixture should see exactly three GETs on it.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
from urllib.parse import urlsplit


class CheckFailed(Exception):
    """Only fixed diagnostics may reach the caller."""


def copied_database(state: Path) -> Path:
    state = state.resolve(strict=True)
    base = state / "sdk-base"
    db = base / ".crawl4ai/crawl4ai.db"
    if (os.environ.get("CRAWL4_AI_BASE_DIRECTORY") != str(base)
            or db.resolve(strict=True) != db or not db.is_file() or db.stat().st_nlink != 1):
        raise CheckFailed("Expected a private SDK copy under STATE/sdk-base")
    # Older migration code also looks under HOME independently of the SDK base.
    if (state / ".crawl4ai").exists():
        raise CheckFailed("Unexpected second SDK directory in STATE")
    os.environ.update(HOME=str(state), HF_HUB_OFFLINE="1", LITELLM_LOCAL_MODEL_COST_MAP="True",
                      CRAWL4AI_NO_CLOUD_NOTICE="1")
    return db


def check_fixture(url: str) -> None:
    parsed = urlsplit(url)
    ip = ipaddress.IPv4Address(parsed.hostname)
    if (not ip.is_global or ip.is_multicast or not parsed.port
            or not re.fullmatch(r"/compat-[a-zA-Z0-9_-]+", parsed.path)
            or url != f"http://{ip}:{parsed.port}{parsed.path}"
            or {name for _, name in socket.if_nameindex()} != {"lo"}):
        raise CheckFailed("Expected the isolated check_rootfs fixture")
    links = json.loads(subprocess.check_output(["ip", "-j", "-4", "addr", "show", "dev", "lo"]))
    if not any(addr["local"] == str(ip) and addr["prefixlen"] == 32
               for link in links for addr in link["addr_info"]):
        raise CheckFailed("Fixture address missing from isolated loopback")


FOLDERS = {"html": "html_content", "cleaned_html": "cleaned_html",
           "markdown": "markdown_content", "extracted_content": "extracted_content",
           "screenshot": "screenshots"}
DIGEST = re.compile("[0-9a-f]{16}")


def read_body(db: Path, field: str, digest: str) -> str:
    import xxhash

    if not DIGEST.fullmatch(digest):
        raise CheckFailed("Invalid copied body reference")
    path = db.parent / FOLDERS[field] / digest
    if path.resolve(strict=True) != path:
        raise CheckFailed("Unexpected link in copied bodies")
    data = path.read_bytes()
    if not data or xxhash.xxh64(data).hexdigest() != digest:
        raise CheckFailed(f"Copied {field} failed hash verification")
    return data.decode("utf-8")


def copied_samples(db: Path, fixture_url: str | None) -> dict:
    """Establish expectations for both formats before importing the SDK."""
    fixture = urlsplit(fixture_url).netloc if fixture_url else None
    samples = {}
    with contextlib.closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT url, success, html, cleaned_html, markdown, extracted_content, screenshot
            FROM crawled_data WHERE html != '' AND markdown != ''
              AND (? IS NULL OR url NOT LIKE 'http://' || ? || '/%')
            ORDER BY success DESC, rowid
        """, (fixture, fixture))
        for row in rows:
            page = [key for key in ("html", "cleaned_html", "markdown") if row[key]]
            html = read_body(db, "html", row["html"])
            historical = bool(DIGEST.fullmatch(html))
            kind = "historical" if historical else "normal"
            if kind in samples:
                continue
            bodies = {"html": html}
            for key in page[1:]:
                bodies[key] = read_body(db, key, row[key])
            if any(bool(DIGEST.fullmatch(text)) != historical for text in bodies.values()):
                continue
            if historical:
                # Verify both levels against raw bytes, independently of the SDK.
                bodies = {key: read_body(db, key, bodies[key]) for key in page}
            if not all(re.search(r"<[a-zA-Z][^<>]*>", bodies[key])
                       for key in page if key != "markdown"):
                continue
            markdown = bodies["markdown"]
            if markdown.lstrip().startswith("{"):
                try:
                    value = json.loads(markdown)
                except ValueError:
                    continue
                if not isinstance(value.get("raw_markdown"), str):
                    continue
                bodies["markdown"] = value["raw_markdown"]
            elif historical and (
                "cleaned_html" not in bodies or bodies["html"] == bodies["cleaned_html"]
                or not markdown.endswith("\n") or DIGEST.fullmatch(markdown.strip())
                or not re.search(r"<body[\s>]", bodies["html"], re.I)
                or not re.search(r"</html>\s*\Z", bodies["html"], re.I)
            ):
                continue
            for key in ("extracted_content", "screenshot"):
                if row[key]:
                    bodies[key] = read_body(db, key, row[key])
            samples[kind] = (row["url"], bool(row["success"]), bodies)
            if len(samples) == 2:
                break
    if not samples:
        raise CheckFailed("No copied row with actual page bodies")
    return samples


async def check_cache(db: Path, fixture_url: str | None) -> tuple[int, int]:
    samples = copied_samples(db, fixture_url)
    from crawl4ai.async_database import async_db_manager

    if Path(async_db_manager.db_path) != db:
        raise CheckFailed("SDK opened an unexpected database")
    async_db_manager.logger.log_file = None
    try:
        for url, success, bodies in samples.values():
            result = await async_db_manager.aget_cached_url(url)
            if result is None or result.success != success or result.url != url:
                raise CheckFailed("SDK could not replay copied record")
            for field, expected in bodies.items():
                if getattr(result, field) != expected:
                    raise CheckFailed(f"SDK {field} differs from copied body")
        return int("normal" in samples), int("historical" in samples)
    finally:
        await async_db_manager.cleanup()


async def render(policy, url: str, adapter, page_type, steps: list[tuple[str, str]]) -> None:
    from crawl4ai import AsyncLogger, AsyncWebCrawler
    from crawl4ai.async_crawler_strategy import AsyncPlaywrightCrawlerStrategy

    await policy.validate_url(url)
    browser = policy.browser_config(None)  # Enforces pinning proxy and strict TLS.
    logger = AsyncLogger(verbose=False)
    strategy = AsyncPlaywrightCrawlerStrategy(browser_config=browser, browser_adapter=adapter, logger=logger)
    navigations = []

    async def observe(page, response, **kwargs):
        navigations.append(isinstance(page, page_type) and page.url == url and response.status == 200)

    strategy.set_hook("after_goto", observe)
    marker = urlsplit(url).path
    async with AsyncWebCrawler(config=browser, crawler_strategy=strategy, logger=logger) as crawler:
        for mode, status in steps:
            navigations.clear()
            config = policy.run_config({"cache_mode": mode})
            config.verbose = False
            config.max_retries = 0
            result = await crawler.arun(url=url, config=config)
            if (not result.success or result.cache_status != status
                    or navigations != ([] if status == "hit" else [True])
                    or marker not in result.html or marker not in (result.markdown or "")):
                raise CheckFailed(f"{page_type.__module__.split('.')[0]} {mode} expected {status}")


async def check_browsers(url: str) -> None:
    from patchright.async_api import Page as PatchrightPage
    from playwright.async_api import Page as PlaywrightPage
    from crawl4ai import PlaywrightAdapter, UndetectedAdapter
    from crawl4ai.agent_mcp.native_policy import NativePolicy
    from crawl4ai.async_database import async_db_manager

    policy = NativePolicy()
    await policy.start()
    try:
        await render(policy, url, PlaywrightAdapter(), PlaywrightPage,
                     [("enabled", "miss"), ("enabled", "hit"), ("write_only", "miss")])
        # The upstream strategy selects the installed Patchright driver by adapter type.
        await render(policy, url, UndetectedAdapter(), PatchrightPage, [("disabled", "miss")])
    finally:
        await policy.close()
        await async_db_manager.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True, help="Disposable check_rootfs state copy")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--cache-only", action="store_true", help="Replay copied records offline")
    group.add_argument("--fixture-url", help="Owned http://IP:PORT/compat-MARK in isolated namespace")
    args = parser.parse_args()
    phase = "copy and fixture validation"
    try:
        # SDK diagnostics and exception messages may include private URLs or bodies.
        with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            db = copied_database(args.state)
            if args.fixture_url:
                check_fixture(args.fixture_url)
            with asyncio.Runner() as runner:
                phase = "copied SDK replay"
                normal, historical = runner.run(check_cache(db, args.fixture_url))
                if args.fixture_url:
                    phase = "browser fixture"
                    runner.run(check_browsers(args.fixture_url))
    except CheckFailed as exc:
        print(f"{phase} failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"{phase} failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(f"Copied SDK records verified (normal={normal}, historical={historical})")
    if args.fixture_url:
        print("Playwright miss, hit, forced fresh and Patchright rendering verified")
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
