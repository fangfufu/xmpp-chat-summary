"""Unit tests for the SQLite warehouse: storage, dedup, filtering, FTS."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import make_record
from xmpp_chat_summary.database import Database


def test_insert_and_query(db: Database) -> None:
    db.insert_message(make_record(body="first message"))
    db.insert_message(make_record(body="second message", offset_minutes=5))
    results = db.query_messages()
    assert len(results) == 2
    assert results[0].body == "first message"
    assert results[1].body == "second message"


def test_dedup_by_stanza_id(db: Database) -> None:
    first = make_record(stanza_id="stanza-1", body="msg")
    duplicate = make_record(stanza_id="stanza-1", body="msg", offset_minutes=99)
    assert db.insert_message(first) is True
    assert db.insert_message(duplicate) is False
    assert len(db.query_messages()) == 1


def test_dedup_by_content_hash(db: Database) -> None:
    first = make_record(body="identical content", offset_minutes=0)
    duplicate = make_record(body="identical content", offset_minutes=0)
    assert first.dedup_id == duplicate.dedup_id
    assert db.insert_message(first) is True
    assert db.insert_message(duplicate) is False
    assert len(db.query_messages()) == 1


def test_time_range_filtering(db: Database) -> None:
    base = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
    db.insert_message(make_record(body="early", offset_minutes=-120))
    db.insert_message(make_record(body="mid", offset_minutes=0))
    db.insert_message(make_record(body="late", offset_minutes=120))
    window = db.query_messages(since=base, until=base + timedelta(minutes=60))
    assert [r.body for r in window] == ["mid"]
    since_only = db.query_messages(since=base + timedelta(minutes=30))
    assert [r.body for r in since_only] == ["late"]


def test_chat_clustering_query(db: Database) -> None:
    db.insert_message(make_record(chat_jid="bob@example.com"))
    db.insert_message(make_record(chat_jid="team@conference.example.com",
                                  nick="Alice"))
    db.insert_message(make_record(chat_jid="carol@example.com"))
    jids = set(db.get_chat_jids())
    assert jids == {
        "bob@example.com",
        "carol@example.com",
        "team@conference.example.com",
    }
    only_bob = db.query_messages(chat_jid="bob@example.com")
    assert len(only_bob) == 1


def test_bulk_insert_counts(db: Database) -> None:
    records = [make_record(body=f"m{i}", offset_minutes=i) for i in range(5)]
    inserted, dup = db.insert_messages(records)
    assert (inserted, dup) == (5, 0)
    inserted, dup = db.insert_messages(records)
    assert (inserted, dup) == (0, 5)


def test_mark_processed(db: Database) -> None:
    for i in range(3):
        db.insert_message(make_record(body=f"m{i}", offset_minutes=i))
    results = db.query_messages()
    db.mark_processed([r.row_id for r in results])
    stats = db.stats()
    assert stats["messages"] == 3
    assert stats["processed"] == 3


def test_fts_search(db: Database) -> None:
    db.insert_message(make_record(body="deploy the staging migration"))
    db.insert_message(make_record(body="lunch at noon", offset_minutes=1))
    results = db.search("staging")
    assert len(results) == 1
    assert "migration" in results[0].body
    assert db.search("nonexistentterm") == []


def test_stats_and_meta(db: Database) -> None:
    db.insert_message(make_record())
    stats = db.stats()
    assert stats["messages"] == 1
    assert stats["chats"] >= 1
    db.set_meta("last_daily_summary_run", "2026-10-10T08:00:00+00:00")
    assert db.get_meta("last_daily_summary_run") == "2026-10-10T08:00:00+00:00"
    assert db.get_meta("missing") is None
    db.set_meta("last_daily_summary_run", "2026-10-11T08:00:00+00:00")
    assert db.get_meta("last_daily_summary_run") == "2026-10-11T08:00:00+00:00"


def test_last_timestamp(db: Database) -> None:
    assert db.last_timestamp() is None
    db.insert_message(make_record(offset_minutes=42))
    last = db.last_timestamp()
    assert last is not None
    assert last.minute == 42
    assert last.tzinfo is not None


def test_room_upsert(db: Database) -> None:
    db.upsert_chat("team@conference.example.com", "Team Room", "muc")
    db.upsert_chat("team@conference.example.com", None, "muc")
    assert db.get_chat_name("team@conference.example.com") == "Team Room"
    chats = db.list_chats()
    assert len(chats) == 1
    assert chats[0]["chat_type"] == "muc"
