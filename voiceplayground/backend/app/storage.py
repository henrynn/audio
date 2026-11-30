"""SQLite persistence for runs (full Run JSON per row, raw responses included)."""
from __future__ import annotations

import sqlite3
import threading

from . import settings
from .models import Run

_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(settings.DB_PATH)
    c.execute(
        "CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, created_at REAL, mode TEXT,"
        " status TEXT, body TEXT)"
    )
    return c


def save_run(run: Run) -> None:
    body = run.model_dump_json()
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO runs (id, created_at, mode, status, body) VALUES (?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET status=excluded.status, body=excluded.body",
            (run.id, run.created_at, run.mode, run.status, body),
        )


def load_run(run_id: str) -> Run | None:
    with _lock, _conn() as c:
        row = c.execute("SELECT body FROM runs WHERE id=?", (run_id,)).fetchone()
    return Run.model_validate_json(row[0]) if row else None


def list_runs(limit: int = 200) -> list[Run]:
    with _lock, _conn() as c:
        rows = c.execute("SELECT body FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [Run.model_validate_json(r[0]) for r in rows]


def delete_run(run_id: str) -> bool:
    with _lock, _conn() as c:
        return c.execute("DELETE FROM runs WHERE id=?", (run_id,)).rowcount > 0
