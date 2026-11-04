"""Persistent, non-expiring document snapshots and capability-protected artifacts."""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import urlencode


class DocumentNotFound(ValueError):
    code = "document_not_found"

    def __init__(self):
        super().__init__(
            "Document not found. Documents have no automatic expiry. Re-run the original retrieval "
            "tool with its original URL/arguments to obtain an ID from this server. "
            "The source URL cannot be recovered from the ID alone."
        )


class ContentStore:
    def __init__(self, root: Path, public_base: str):
        self.root = root
        self.public_base = public_base.rstrip("/")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.root / "artifacts").mkdir(exist_ok=True, mode=0o700)
        key_path = self.root / ".download-key"
        try:
            with key_path.open("xb") as f:
                os.chmod(key_path, 0o600)
                f.write(secrets.token_bytes(32))
        except FileExistsError:
            pass
        self.key = key_path.read_bytes()
        if len(self.key) != 32 or key_path.stat().st_mode & 0o077:
            raise ValueError("The artifact signing key must be private and 32 bytes long.")
        self.database = self.root / "content.sqlite3"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY, text TEXT NOT NULL, kind TEXT NOT NULL,
                    source_url TEXT, stored_at TEXT NOT NULL, last_seen_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, mime_type TEXT NOT NULL,
                    filename TEXT NOT NULL, size_bytes INTEGER NOT NULL,
                    metadata TEXT NOT NULL, stored_at TEXT NOT NULL,
                    UNIQUE(sha256, mime_type)
                );
            """)
        self.database.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def put_document(self, text: str, *, kind: str, source_url: str | None = None) -> str:
        identity = json.dumps([kind, source_url, text], ensure_ascii=False).encode()
        identifier = hashlib.sha256(identity).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            db.execute("""INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET last_seen_at=excluded.last_seen_at""",
                (identifier, text, kind, source_url, now, now))
        return identifier

    def get_document(self, identifier: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT * FROM documents WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise DocumentNotFound()
        return dict(row)

    def token(self, identifier: str) -> str:
        return hmac.new(self.key, identifier.encode(), hashlib.sha256).hexdigest()

    def put_artifact(self, data: bytes, *, mime_type: str, filename: str, metadata: dict) -> dict:
        digest = hashlib.sha256(data).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM artifacts WHERE sha256=? AND mime_type=?", (digest, mime_type)).fetchone()
            if row is None:
                identifier = secrets.token_hex(32)
                path = self.root / "artifacts" / identifier
                with path.open("xb") as f:
                    os.chmod(path, 0o600)
                    f.write(data)
                filename = re.sub(r"[^a-zA-Z0-9_.-]", "_", filename)[:100]
                db.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (identifier, digest, mime_type, filename, len(data), json.dumps(metadata), now))
                row = db.execute("SELECT * FROM artifacts WHERE id=?", (identifier,)).fetchone()
        return self.artifact_metadata(dict(row))

    def artifact_metadata(self, row: dict) -> dict:
        return {"artifact_id": row["id"], "download_url":
                f"{self.public_base}/artifacts/{row['id']}?{urlencode({'token': self.token(row['id'])})}",
                "mime_type": row["mime_type"], "filename": row["filename"],
                "size_bytes": row["size_bytes"], "sha256": row["sha256"],
                "stored_at": row["stored_at"], **json.loads(row["metadata"])}

    def resolve_artifact(self, identifier: str, token: str) -> tuple[Path, dict]:
        if not re.fullmatch(r"[0-9a-f]{64}", identifier) or not hmac.compare_digest(self.token(identifier), token):
            raise ValueError("Artifact not found")
        with self.connect() as db:
            row = db.execute("SELECT * FROM artifacts WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("Artifact not found")
        return self.root / "artifacts" / identifier, dict(row)
