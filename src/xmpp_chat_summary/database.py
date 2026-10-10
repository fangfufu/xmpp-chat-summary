"""SQLite message warehouse: storage, deduplication, and querying.

Timestamps are stored as UTC strings in ``YYYY-MM-DD HH:MM:SS.ffffff``
format so that lexicographic ordering matches chronological ordering.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from .models import MessageRecord

TS_FORMAT = "%Y-%m-%d %H:%M:%S.%f"

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms_and_contacts (
    jid TEXT PRIMARY KEY,
    name TEXT,
    chat_type TEXT NOT NULL CHECK (chat_type IN ('direct', 'muc')),
    is_monitored INTEGER NOT NULL DEFAULT 1,
    priority INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stanza_id TEXT UNIQUE,
    chat_jid TEXT NOT NULL,
    sender_jid TEXT NOT NULL,
    sender_nick TEXT,
    direction TEXT NOT NULL CHECK (direction IN ('incoming', 'outgoing')),
    timestamp TIMESTAMP NOT NULL,
    body TEXT NOT NULL,
    raw_payload TEXT,
    is_processed INTEGER DEFAULT 0,
    FOREIGN KEY(chat_jid) REFERENCES rooms_and_contacts(jid)
);

CREATE INDEX IF NOT EXISTS idx_messages_chat_time ON messages (chat_jid, timestamp);
CREATE INDEX IF NOT EXISTS idx_messages_stanza_id ON messages (stanza_id);
CREATE INDEX IF NOT EXISTS idx_messages_time ON messages (timestamp);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    body, content='messages', content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS messages_fts_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, body) VALUES (new.id, new.body);
END;

CREATE TRIGGER IF NOT EXISTS messages_fts_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, body) VALUES ('delete', old.id, old.body);
END;

CREATE TRIGGER IF NOT EXISTS messages_fts_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, body) VALUES ('delete', old.id, old.body);
    INSERT INTO messages_fts(rowid, body) VALUES (new.id, new.body);
END;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _to_db_ts(value: datetime) -> str:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.strftime(TS_FORMAT)


def _from_db_ts(value: str) -> datetime:
    dt = datetime.strptime(value, TS_FORMAT)
    return dt.replace(tzinfo=timezone.utc)


class Database:
    """Thin repository layer over the local SQLite warehouse."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._conn: sqlite3.Connection | None = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.path))
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            self._conn.commit()
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Rooms / contacts
    # ------------------------------------------------------------------

    def upsert_chat(
        self,
        jid: str,
        name: str | None = None,
        chat_type: str = "direct",
        is_monitored: int = 1,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO rooms_and_contacts (jid, name, chat_type, is_monitored)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(jid) DO UPDATE SET
                name = COALESCE(excluded.name, rooms_and_contacts.name),
                chat_type = excluded.chat_type,
                is_monitored = excluded.is_monitored
            """,
            (jid, name, chat_type, is_monitored),
        )
        self.conn.commit()

    def get_chat_name(self, jid: str) -> str | None:
        row = self.conn.execute(
            "SELECT name FROM rooms_and_contacts WHERE jid = ?", (jid,)
        ).fetchone()
        return row["name"] if row else None

    def list_chats(self) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT rc.jid, rc.name, rc.chat_type,
                   COUNT(m.id) AS message_count,
                   MAX(m.timestamp) AS last_message
            FROM rooms_and_contacts rc
            LEFT JOIN messages m ON m.chat_jid = rc.jid
            GROUP BY rc.jid
            ORDER BY last_message DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------

    def insert_message(self, record: MessageRecord) -> bool:
        """Insert one message, deduplicating on XEP-0359 id or content hash.

        Returns ``True`` when a new row was stored, ``False`` on duplicate.
        """
        chat_type = "muc" if "@conference." in record.chat_jid else "direct"
        self.upsert_chat(record.chat_jid, record.sender_nick, chat_type)
        payload = json.dumps(record.raw_payload) if record.raw_payload else None
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO messages
                (stanza_id, chat_jid, sender_jid, sender_nick, direction,
                 timestamp, body, raw_payload)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.dedup_id,
                record.chat_jid,
                record.sender_jid,
                record.sender_nick,
                record.direction,
                _to_db_ts(record.timestamp),
                record.body,
                payload,
            ),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def insert_messages(self, records: Iterable[MessageRecord]) -> tuple[int, int]:
        """Bulk insert. Returns ``(inserted, duplicates)``."""
        inserted = duplicates = 0
        for record in records:
            if self.insert_message(record):
                inserted += 1
            else:
                duplicates += 1
        return inserted, duplicates

    def query_messages(
        self,
        chat_jid: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        direction: str | None = None,
        limit: int | None = None,
        order: str = "ASC",
    ) -> list[MessageRecord]:
        clauses: list[str] = []
        params: list[object] = []
        if chat_jid:
            clauses.append("chat_jid = ?")
            params.append(chat_jid)
        if since is not None:
            clauses.append("timestamp >= ?")
            params.append(_to_db_ts(since))
        if until is not None:
            clauses.append("timestamp <= ?")
            params.append(_to_db_ts(until))
        if direction:
            clauses.append("direction = ?")
            params.append(direction)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        order = "ASC" if order.upper() == "ASC" else "DESC"
        query = f"SELECT * FROM messages {where} ORDER BY timestamp {order}, id {order}"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        rows = self.conn.execute(query, params).fetchall()
        return [self._row_to_record(r) for r in rows]

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> MessageRecord:
        payload = json.loads(row["raw_payload"]) if row["raw_payload"] else None
        return MessageRecord(
            chat_jid=row["chat_jid"],
            sender_jid=row["sender_jid"],
            sender_nick=row["sender_nick"],
            direction=row["direction"],
            timestamp=_from_db_ts(row["timestamp"]),
            body=row["body"],
            stanza_id=row["stanza_id"],
            raw_payload=payload,
            row_id=row["id"],
        )

    def get_chat_jids(
        self, since: datetime | None = None, until: datetime | None = None
    ) -> list[str]:
        clauses: list[str] = []
        params: list[object] = []
        if since is not None:
            clauses.append("timestamp >= ?")
            params.append(_to_db_ts(since))
        if until is not None:
            clauses.append("timestamp <= ?")
            params.append(_to_db_ts(until))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.conn.execute(
            f"SELECT DISTINCT chat_jid FROM messages {where} ORDER BY chat_jid", params
        ).fetchall()
        return [r["chat_jid"] for r in rows]

    def mark_processed(self, ids: list[int]) -> None:
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        self.conn.execute(f"UPDATE messages SET is_processed = 1 WHERE id IN ({placeholders})", ids)
        self.conn.commit()

    def count_messages(
        self,
        chat_jid: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> int:
        clauses: list[str] = []
        params: list[object] = []
        if chat_jid:
            clauses.append("chat_jid = ?")
            params.append(chat_jid)
        if since is not None:
            clauses.append("timestamp >= ?")
            params.append(_to_db_ts(since))
        if until is not None:
            clauses.append("timestamp <= ?")
            params.append(_to_db_ts(until))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        row = self.conn.execute(f"SELECT COUNT(*) AS n FROM messages {where}", params).fetchone()
        return int(row["n"])

    def last_timestamp(self) -> datetime | None:
        row = self.conn.execute("SELECT MAX(timestamp) AS ts FROM messages").fetchone()
        if row is None or row["ts"] is None:
            return None
        return _from_db_ts(row["ts"])

    def search(self, query: str, limit: int = 50) -> list[MessageRecord]:
        """Full-text search over message bodies using SQLite FTS5."""
        phrase = query.strip().replace('"', '""')
        rows = self.conn.execute(
            """
            SELECT m.* FROM messages m
            JOIN messages_fts f ON f.rowid = m.id
            WHERE messages_fts MATCH ?
            ORDER BY rank, m.timestamp DESC
            LIMIT ?
            """,
            (f'"{phrase}"', limit),
        ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def stats(self) -> dict:
        messages = self.conn.execute("SELECT COUNT(*) AS n FROM messages").fetchone()
        chats = self.conn.execute("SELECT COUNT(*) AS n FROM rooms_and_contacts").fetchone()
        processed = self.conn.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE is_processed = 1"
        ).fetchone()
        return {
            "database_path": str(self.path),
            "messages": int(messages["n"]),
            "processed": int(processed["n"]),
            "chats": int(chats["n"]),
            "first_message": (
                self._row_ts(
                    self.conn.execute("SELECT MIN(timestamp) AS ts FROM messages").fetchone()
                )
            ),
            "last_message": (
                self._row_ts(
                    self.conn.execute("SELECT MAX(timestamp) AS ts FROM messages").fetchone()
                )
            ),
        }

    @staticmethod
    def _row_ts(row: sqlite3.Row) -> str | None:
        return row["ts"] if row and row["ts"] else None

    # ------------------------------------------------------------------
    # Meta key/value (scheduler state)
    # ------------------------------------------------------------------

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default
