"""
Event-sourced run logging for agent turns.
Deps: sqlite3 (stdlib only).
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Final

# Root is 95% full. The DB lives on /data.
DB_PATH: Final[Path] = Path("/data/agent/run_events.sqlite3")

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
        self._path = path
        self._conn: sqlite3.Connection | None = None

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

    def append(
        self,
        run_id: str,
        event_type: str,
        data: dict[str, Any],
        event_id: str | None = None,
        seq: int | None = None,
    ) -> tuple[str, int]:
        """Append one event. Returns (event_id, seq)."""
        if self._conn is None:
            raise RuntimeError("RunEventStore.connect() was not called")

        if event_id is None:
            import uuid
            event_id = f"evt_{uuid.uuid4().hex[:12]}"

        if seq is None:
            cur = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id = ?",
                (run_id,),
            )
            seq = cur.fetchone()[0]

        ts = time.time()
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))

        self._conn.execute(
            "INSERT OR REPLACE INTO run_events (event_id, run_id, seq, ts, event_type, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (event_id, run_id, seq, ts, event_type, payload),
        )
        self._conn.commit()
        return event_id, seq

    def replay(self, run_id: str, from_seq: int = 0) -> list[dict[str, Any]]:
        """Replay events for a run from a given sequence number."""
        if self._conn is None:
            raise RuntimeError("RunEventStore.connect() was not called")

        cur = self._conn.execute(
            "SELECT event_id, run_id, seq, ts, event_type, data "
            "FROM run_events WHERE run_id = ? AND seq >= ? ORDER BY seq",
            (run_id, from_seq),
        )
        rows = cur.fetchall()
        events = []
        for row in rows:
            event_id, run_id, seq, ts, event_type, data = row
            events.append({
                "event_id": event_id,
                "run_id": run_id,
                "seq": seq,
                "ts": ts,
                "event_type": event_type,
                "data": json.loads(data),
            })
        return events
