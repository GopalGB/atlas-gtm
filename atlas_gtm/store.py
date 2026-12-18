"""Workspace: files on disk + a small SQLite index so runs, artifacts and accounts persist."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    finished_at REAL,
    cost_usd REAL DEFAULT 0,
    result_json TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    path TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    domain TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    data_json TEXT NOT NULL,
    score REAL,
    tier TEXT,
    updated_at REAL NOT NULL
);
"""


def slugify(text: str, max_len: int = 60) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_len].rstrip("-") or "untitled"


class Workspace:
    def __init__(self, root: Path | str = "workspace") -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.root / "atlas.db", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()

    # ------------------------------------------------------------------ runs
    def start_run(self, kind: str, title: str) -> str:
        run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{slugify(title, 40)}"
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO runs (id, kind, title, status, created_at) VALUES (?, ?, ?, 'running', ?)",
                (run_id, kind, title, time.time()),
            )
            self._db.commit()
        return run_id

    def finish_run(self, run_id: str, status: str, cost_usd: float, result: Any = None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE runs SET status=?, finished_at=?, cost_usd=?, result_json=? WHERE id=?",
                (status, time.time(), cost_usd, json.dumps(result, default=str) if result is not None else None, run_id),
            )
            self._db.commit()

    def get_run(self, run_id: str) -> dict | None:
        row = self._db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["result"] = json.loads(d.pop("result_json") or "null")
        return d

    def list_runs(self, limit: int = 50) -> list[dict]:
        rows = self._db.execute(
            "SELECT id, kind, title, status, created_at, cost_usd FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ artifacts
    def save_artifact(self, run_id: str | None, kind: str, title: str, content: str | dict | list, ext: str = "md") -> Path:
        folder = self.root / "artifacts" / (run_id or "adhoc")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{slugify(kind, 20)}-{slugify(title)}.{ext}"
        if isinstance(content, (dict, list)):
            path.write_text(json.dumps(content, indent=2, default=str), encoding="utf-8")
        else:
            path.write_text(content, encoding="utf-8")
        with self._lock:
            self._db.execute(
                "INSERT INTO artifacts (run_id, kind, title, path, created_at) VALUES (?, ?, ?, ?, ?)",
                (run_id, kind, title, str(path), time.time()),
            )
            self._db.commit()
        return path

    def list_artifacts(self, run_id: str | None = None) -> list[dict]:
        if run_id:
            rows = self._db.execute("SELECT * FROM artifacts WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
        else:
            rows = self._db.execute("SELECT * FROM artifacts ORDER BY id DESC LIMIT 200").fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ accounts (CRM-lite)
    def upsert_account(self, domain: str, name: str, data: dict, score: float | None = None, tier: str | None = None) -> None:
        with self._lock:
            self._db.execute(
                """INSERT INTO accounts (domain, name, data_json, score, tier, updated_at) VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(domain) DO UPDATE SET name=excluded.name, data_json=excluded.data_json,
                   score=COALESCE(excluded.score, accounts.score), tier=COALESCE(excluded.tier, accounts.tier),
                   updated_at=excluded.updated_at""",
                (domain.lower(), name, json.dumps(data, default=str), score, tier, time.time()),
            )
            self._db.commit()

    def get_account(self, domain: str) -> dict | None:
        row = self._db.execute("SELECT * FROM accounts WHERE domain=?", (domain.lower(),)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["data"] = json.loads(d.pop("data_json"))
        return d

    def list_accounts(self, limit: int = 200) -> list[dict]:
        rows = self._db.execute(
            "SELECT domain, name, score, tier, updated_at FROM accounts ORDER BY score DESC NULLS LAST LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]
