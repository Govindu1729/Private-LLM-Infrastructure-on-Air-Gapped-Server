from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Final

# Root is 95% full. The DB lives on /data.
DB_PATH: Final[Path] = Path(
    "/data/govindu.srimaan/summer-project/agent/backend/run_events.sqlite3"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS run_events (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ts REAL NOT NULL,
    event_type TEXT NOT NULL,
    data TEXT NOT NULL,
    UNIQUE(run_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_run_events_run ON run_events(run_id, seq);
"""


class RunEventStore:
    def __init__(self, path: Path = DB_PATH) -> None:
        self._seq: dict[str, int] = {}   # kept for warm_seq() compatibility
        self._lock = asyncio.Lock()      # serializes all DB access
        self._path = path
        self._conn: sqlite3.Connection | None = None

    # ---------- lifecycle (sync, called from lifespan) ----------
    def connect(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._path), check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(_SCHEMA)
        self._conn = conn

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    # ---------- append ----------
    def _append_sync(
        self,
        run_id: str,
        event_type: str,
        data: dict[str, Any],
        model_id: str | None,
        event_id: str | None,
        seq: int | None,
    ) -> tuple[str, int]:
        if self._conn is None:
            raise RuntimeError("RunEventStore.connect() was not called")
        if event_id is None:
            event_id = f"evt_{uuid.uuid4().hex[:12]}"
        if model_id is not None and "model_id" not in data:
            data = {**data, "model_id": model_id}
        ts = time.time()
        payload = json.dumps(
            data, ensure_ascii=False, separators=(",", ":"), default=str
        )
        with self._conn:  # one transaction; commits or rolls back
            if seq is None:
                # seq is assigned inside the INSERT, so it's atomic
                self._conn.execute(
                    "INSERT INTO run_events (event_id, run_id, seq, ts, event_type, data) "
                    "SELECT ?, ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ? "
                    "FROM run_events WHERE run_id = ?",
                    (event_id, run_id, ts, event_type, payload, run_id),
                )
                seq = int(
                    self._conn.execute(
                        "SELECT seq FROM run_events WHERE event_id = ?", (event_id,)
                    ).fetchone()[0]
                )
            else:
                self._conn.execute(
                    "INSERT INTO run_events (event_id, run_id, seq, ts, event_type, data) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (event_id, run_id, seq, ts, event_type, payload),
                )
        self._seq[run_id] = seq
        return event_id, seq

    async def append(
        self,
        run_id: str,
        event_type: str,
        data: dict[str, Any],
        model_id: str | None = None,
        event_id: str | None = None,
        seq: int | None = None,
    ) -> tuple[str, int]:
        """Append one event. Returns (event_id, seq)."""
        async with self._lock:
            return await asyncio.to_thread(
                self._append_sync, run_id, event_type, data, model_id, event_id, seq
            )

    # ---------- read ----------
    def _replay_sync(self, run_id: str, from_seq: int = 0) -> list[dict[str, Any]]:
        """Replay events for a run from a given sequence number."""
        if self._conn is None:
            raise RuntimeError("RunEventStore.connect() was not called")
        rows = self._conn.execute(
            "SELECT event_id, run_id, seq, ts, event_type, data "
            "FROM run_events WHERE run_id = ? AND seq >= ? ORDER BY seq",
            (run_id, from_seq),
        ).fetchall()
        return [
            {
                "event_id": e, "run_id": r, "seq": s, "ts": t,
                "event_type": et, "data": json.loads(d),
            }
            for (e, r, s, t, et, d) in rows
        ]

    async def replay(self, run_id: str, from_seq: int = 0) -> list[dict[str, Any]]:
        async with self._lock:
            return await asyncio.to_thread(self._replay_sync, run_id, from_seq)

    async def warm_seq(self, run_id: str) -> None:
        """Compatibility shim. append() derives seq from the DB, so nothing to warm."""
        return None
