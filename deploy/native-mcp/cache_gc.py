#!/usr/bin/env python3
"""Inspect and optionally prune old Crawl4AI SDK cache and MCP ContentStore entries.

Dry-run by default. Pass --apply only after draining or stopping writers if pruning
the live host stores.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import time


DEFAULT_SDK_DIR = Path.home() / ".crawl4ai_cache"
DEFAULT_CONTENT_DIR = Path.home() / ".local/share/crawl4ai-mcp"
SDK_CONTENT_SUBDIRS = {
    "html": "html_content",
    "cleaned_html": "cleaned_html",
    "markdown": "markdown_content",
}


def _dir_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def inspect_sdk(sdk_dir: Path, max_age_days: int | None, apply: bool) -> dict:
    db_path = sdk_dir / "crawl4ai.db"
    if not db_path.is_file():
        return {"present": False, "path": str(db_path)}
    mode = "" if apply else "?mode=ro"
    conn = sqlite3.connect(f"file:{db_path}{mode}", uri=True, timeout=10)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        total_rows = conn.execute("SELECT COUNT(*) FROM crawled_data").fetchone()[0]
        report = {
            "present": True,
            "path": str(db_path),
            "integrity": integrity,
            "db_bytes": db_path.stat().st_size,
            "total_dir_bytes": _dir_bytes(sdk_dir),
            "rows": total_rows,
        }
        if max_age_days is not None:
            cutoff = time.time() - max_age_days * 86400
            old_rows = conn.execute(
                "SELECT url FROM crawled_data WHERE cached_at IS NOT NULL AND cached_at < ?",
                (cutoff,),
            ).fetchall()
            report["eligible_old_rows"] = len(old_rows)
            if apply and old_rows:
                if integrity != "ok":
                    raise RuntimeError(f"Refusing to prune unhealthy SDK DB: {integrity}")
                conn.execute(
                    "DELETE FROM crawled_data WHERE cached_at IS NOT NULL AND cached_at < ?",
                    (cutoff,),
                )
                conn.commit()
                # Remove content hash files no longer referenced by any remaining row.
                removed_blobs = 0
                for col, sub in SDK_CONTENT_SUBDIRS.items():
                    referenced = {
                        r[0] for r in conn.execute(f"SELECT {col} FROM crawled_data WHERE {col} IS NOT NULL")
                    }
                    # Preserve second-layer double-hashed targets referenced inside retained hash files.
                    sub_dir = sdk_dir / sub
                    if not sub_dir.is_dir():
                        continue
                    second_layer = set()
                    for ref in list(referenced):
                        p = sub_dir / ref
                        if p.is_file() and p.stat().st_size <= 64:
                            body = p.read_text(errors="ignore").strip()
                            if len(body) == 16:
                                second_layer.add(body)
                    keep = referenced | second_layer
                    for f in sub_dir.iterdir():
                        if f.is_file() and f.name not in keep:
                            f.unlink()
                            removed_blobs += 1
                report["pruned_rows"] = len(old_rows)
                report["removed_blobs"] = removed_blobs
        return report
    finally:
        conn.close()


def inspect_content_store(content_dir: Path, max_age_days: int | None, apply: bool) -> dict:
    db_path = content_dir / "content.sqlite3"
    if not db_path.is_file():
        return {"present": False, "path": str(db_path)}
    mode = "" if apply else "?mode=ro"
    conn = sqlite3.connect(f"file:{db_path}{mode}", uri=True, timeout=10)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        arts = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        report = {
            "present": True,
            "path": str(db_path),
            "integrity": integrity,
            "db_bytes": db_path.stat().st_size,
            "total_dir_bytes": _dir_bytes(content_dir),
            "documents": docs,
            "artifacts": arts,
        }
        if max_age_days is not None:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
            old_docs = conn.execute(
                "SELECT COUNT(*) FROM documents WHERE last_seen_at < ?", (cutoff_iso,)
            ).fetchone()[0]
            report["eligible_old_documents"] = old_docs
            if apply and old_docs:
                if integrity != "ok":
                    raise RuntimeError(f"Refusing to prune unhealthy ContentStore DB: {integrity}")
                conn.execute("DELETE FROM documents WHERE last_seen_at < ?", (cutoff_iso,))
                conn.commit()
                report["pruned_documents"] = old_docs
        return report
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-dir", type=Path, default=DEFAULT_SDK_DIR)
    parser.add_argument("--content-dir", type=Path, default=DEFAULT_CONTENT_DIR)
    parser.add_argument("--max-age-days", type=int, default=None,
                        help="Select entries older than N days (by cached_at / last_seen_at).")
    parser.add_argument("--apply", action="store_true",
                        help="Actually delete eligible entries (default is read-only dry-run).")
    args = parser.parse_args()
    if args.max_age_days is not None and args.max_age_days < 1:
        raise SystemExit("--max-age-days must be >= 1")
    result = {
        "mode": "apply" if args.apply else "dry_run",
        "max_age_days": args.max_age_days,
        "sdk_cache": inspect_sdk(args.sdk_dir, args.max_age_days, args.apply),
        "content_store": inspect_content_store(args.content_dir, args.max_age_days, args.apply),
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
