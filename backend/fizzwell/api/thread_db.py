"""Persist UI threads (title + turns) to a small SQLite file so a server restart keeps them.

This is the app's own writable store, separate from the read-only analytics database `fizzwell.db`.
Each thread is one row holding JSON; turns are already JSON-safe (they are what `/api/threads/{id}` returns).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

_SCHEMA = "CREATE TABLE IF NOT EXISTS threads (thread_id TEXT PRIMARY KEY, data TEXT NOT NULL)"


class ThreadDB:
    def __init__(self, path: Path | None) -> None:
        self.path = path  # None disables persistence (used by tests)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                conn.execute(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        assert self.path is not None
        return sqlite3.connect(self.path, timeout=5)

    def load_all(self) -> dict[str, dict[str, Any]]:
        if self.path is None:
            return {}
        with self._connect() as conn:
            rows = conn.execute("SELECT thread_id, data FROM threads").fetchall()
        threads: dict[str, dict[str, Any]] = {}
        for tid, data in rows:
            try:
                thread = json.loads(data)
            except json.JSONDecodeError:
                continue  # skip a corrupt row rather than fail startup
            if isinstance(thread, dict) and isinstance(thread.get("turns"), list):
                threads[tid] = thread
        return threads

    def save(self, thread: dict[str, Any]) -> None:
        if self.path is None:
            return
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO threads (thread_id, data) VALUES (?, ?) "
                "ON CONFLICT(thread_id) DO UPDATE SET data = excluded.data",
                (thread["thread_id"], json.dumps(thread, ensure_ascii=False, default=str)),
            )

    def delete(self, thread_id: str) -> None:
        if self.path is None:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM threads WHERE thread_id = ?", (thread_id,))

    def clear(self) -> None:
        if self.path is None:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM threads")
