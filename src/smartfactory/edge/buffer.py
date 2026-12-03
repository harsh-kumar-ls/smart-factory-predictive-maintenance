"""Bounded, disk-persisted store-and-forward buffer (SQLite, WAL mode).

Every outgoing message is written here *before* it is published and deleted only
after the broker acknowledged it, so a power cut or network outage loses nothing
beyond the configured bound. When the bound is exceeded the *oldest* messages are
dropped (recent condition data is worth more than stale data) and counted.
The buffer also persists the per-device sequence counter so ``seq`` stays monotonic
across restarts, which lets the bridge de-duplicate QoS 1 redeliveries.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    payload BLOB NOT NULL,
    qos INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL DEFAULT (julianday('now'))
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
"""


@dataclass(frozen=True)
class BufferedMessage:
    id: int
    topic: str
    payload: bytes
    qos: int


class SqliteBuffer:
    def __init__(self, path: str | Path = ":memory:", max_messages: int = 50_000) -> None:
        if max_messages < 1:
            raise ValueError("max_messages must be >= 1")
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.max_messages = max_messages
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(_SCHEMA)

    # ------------------------------------------------------------------ meta
    def _meta_get(self, key: str) -> int:
        row = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return int(row[0]) if row else 0

    def _meta_add(self, key: str, delta: int) -> None:
        self._db.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = value + excluded.value",
            (key, delta),
        )

    def next_seq(self) -> int:
        """Return the next message sequence number (persisted, starts at 0)."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                seq = self._meta_get("seq")
                self._meta_add("seq", 1)
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return seq

    @property
    def dropped(self) -> int:
        with self._lock:
            return self._meta_get("dropped")

    # ----------------------------------------------------------------- queue
    def put(self, topic: str, payload: bytes, qos: int = 1) -> int:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                cur = self._db.execute(
                    "INSERT INTO outbox(topic, payload, qos) VALUES(?, ?, ?)",
                    (topic, sqlite3.Binary(payload), qos),
                )
                count = self._db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
                overflow = count - self.max_messages
                if overflow > 0:
                    self._db.execute(
                        "DELETE FROM outbox WHERE id IN "
                        "(SELECT id FROM outbox ORDER BY id LIMIT ?)",
                        (overflow,),
                    )
                    self._meta_add("dropped", overflow)
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            return int(cur.lastrowid or 0)

    def peek(self, limit: int = 100) -> list[BufferedMessage]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, topic, payload, qos FROM outbox ORDER BY id LIMIT ?", (limit,)
            ).fetchall()
        return [BufferedMessage(r[0], r[1], bytes(r[2]), r[3]) for r in rows]

    def ack(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._lock:
            self._db.executemany("DELETE FROM outbox WHERE id=?", [(i,) for i in ids])

    def __len__(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._db.close()
