from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS workspaces (
  id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, label TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_preferences (
  workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id), hidden INTEGER NOT NULL DEFAULT 0,
  pinned INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, workspace_id TEXT REFERENCES workspaces(id), title TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  summary_through_run_id TEXT, summary_updated_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), status TEXT NOT NULL, mode TEXT NOT NULL,
  request_json TEXT NOT NULL, summary TEXT, stop_reason TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS uploads (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), name TEXT NOT NULL,
  storage_path TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, mime_type TEXT NOT NULL,
  declared_mime_type TEXT, bytes INTEGER NOT NULL, sha256 TEXT NOT NULL,
  metadata_json TEXT NOT NULL, extracted_text TEXT NOT NULL, text_truncated INTEGER NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_uploads (
  run_id TEXT NOT NULL REFERENCES runs(id), upload_id TEXT NOT NULL REFERENCES uploads(id),
  ordinal INTEGER NOT NULL, PRIMARY KEY (run_id, upload_id)
);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), role TEXT NOT NULL, content TEXT NOT NULL,
  status TEXT NOT NULL, ordinal INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  run_id TEXT NOT NULL REFERENCES runs(id), seq INTEGER NOT NULL, type TEXT NOT NULL,
  payload_json TEXT NOT NULL, timestamp TEXT NOT NULL, PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), tool_call_id TEXT NOT NULL,
  kind TEXT NOT NULL, summary TEXT NOT NULL, payload_hash TEXT NOT NULL, status TEXT NOT NULL,
  expires_at TEXT NOT NULL, payload_json TEXT NOT NULL, details_json TEXT NOT NULL,
  created_at TEXT NOT NULL, decided_at TEXT
);
CREATE TABLE IF NOT EXISTS patches (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), workspace_id TEXT NOT NULL REFERENCES workspaces(id),
  path TEXT NOT NULL, before_content TEXT NOT NULL, before_existed INTEGER NOT NULL,
  before_sha256 TEXT NOT NULL, after_sha256 TEXT NOT NULL, status TEXT NOT NULL,
  created_at TEXT NOT NULL, undone_at TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), kind TEXT NOT NULL, name TEXT NOT NULL,
  content TEXT NOT NULL, bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, patch_id TEXT REFERENCES patches(id),
  created_at TEXT NOT NULL, storage_path TEXT, mime_type TEXT
);
CREATE TABLE IF NOT EXISTS idempotency (
  scope TEXT NOT NULL, key TEXT NOT NULL, request_hash TEXT NOT NULL, response_json TEXT NOT NULL,
  PRIMARY KEY (scope, key)
);
"""


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as connection:
            connection.executescript(SCHEMA)
            self._add_missing_columns(connection, "sessions", {
                "workspace_id": "TEXT REFERENCES workspaces(id)",
                "summary": "TEXT NOT NULL DEFAULT ''",
                "summary_through_run_id": "TEXT",
                "summary_updated_at": "TEXT",
            })
            self._add_missing_columns(connection, "artifacts", {
                "storage_path": "TEXT",
                "mime_type": "TEXT",
            })
            self._add_missing_columns(connection, "workspace_preferences", {
                "pinned": "INTEGER NOT NULL DEFAULT 0",
            })

    @staticmethod
    def _add_missing_columns(
        connection: sqlite3.Connection, table: str, columns: dict[str, str]
    ) -> None:
        existing = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        for name, declaration in columns.items():
            if name not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=5000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def one(self, sql: str, args: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(sql, args).fetchone()
            return dict(row) if row else None

    def many(self, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(sql, args).fetchall()]

    def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
        with self.connect() as connection:
            connection.execute(sql, args)

    def idempotent(self, scope: str, key: str, request_hash: str) -> dict[str, Any] | None:
        row = self.one("SELECT request_hash, response_json FROM idempotency WHERE scope=? AND key=?", (scope, key))
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise ValueError("IDEMPOTENCY_CONFLICT")
        return json.loads(row["response_json"])

    def remember(self, scope: str, key: str, request_hash: str, response: dict[str, Any]) -> None:
        self.execute(
            "INSERT INTO idempotency(scope,key,request_hash,response_json) VALUES(?,?,?,?)",
            (scope, key, request_hash, json.dumps(response, ensure_ascii=False)),
        )
