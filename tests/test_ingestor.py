"""Tests for XMPP stanza normalization, filtering, and flood guard."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from conftest import make_record  # noqa: F401 (ensure imports resolve)
from xmpp_chat_summary.xmpp_ingestor import (
    XmppIngestor,
    _chunk_text,
    extract_stanza_timestamp,
)


def make_ingestor(tmp_path: Path) -> XmppIngestor:
    from xmpp_chat_summary.config import (
        Config,
        LlmConfig,
        ScheduleConfig,
        StorageConfig,
        XmppConfig,
    )
    from xmpp_chat_summary.database import Database

    db = Database(tmp_path / "test.db")
    config = Config(
        xmpp=XmppConfig(
            jid="alice@example.com/summarizer",
            password="pw",
            ignore_jids=["bot@example.com"],
            ignore_patterns=[r"^!.*"],
        ),
        llm=LlmConfig(),
        storage=StorageConfig(),
        schedule=ScheduleConfig(),
    )
    return XmppIngestor(config, db)


class FakeMsg:
    """Mimics the interface access of a slixmpp Message stanza."""

    def __init__(self, values: dict, attrs: dict):
        self._values = values
        self.xml = SimpleNamespace(get=lambda k, d=None: attrs.get(k, d))

    def get(self, key, default=None):
        return self._values.get(key, default)

    def __getitem__(self, key):
        if key in self._values:
            return self._values[key]
        raise KeyError(key)


def fake_message(
    body: str,
    from_jid: str,
    to_jid: str = "alice@example.com/summarizer",
    msg_id: str = "id-1",
    msg_type: str = "chat",
    timestamp_attr: str | None = None,
) -> FakeMsg:
    attrs: dict[str, str] = {}
    if timestamp_attr:
        attrs["timestamp"] = timestamp_attr
    values = {"id": msg_id, "body": body, "from": from_jid, "to": to_jid,
              "type": msg_type}
    return FakeMsg(values, attrs)


def test_normalize_direct_incoming(tmp_path: Path) -> None:
    ingestor = make_ingestor(tmp_path)
    msg = fake_message("hi there", "bob@example.com")
    rec = ingestor._normalize_direct(msg, "incoming")
    assert rec is not None
    assert rec.chat_jid == "bob@example.com"
    assert rec.sender_jid == "bob@example.com"
    assert rec.direction == "incoming"
    assert rec.body == "hi there"
    assert rec.stanza_id == "id-1"
    ingestor.db.close()


def test_normalize_direct_outgoing(tmp_path: Path) -> None:
    ingestor = make_ingestor(tmp_path)
    msg = fake_message("my reply", "alice@example.com/phone",
                       to_jid="carol@example.com")
    rec = ingestor._normalize_direct(msg, "outgoing")
    assert rec is not None
    assert rec.chat_jid == "carol@example.com"
    assert rec.direction == "outgoing"
    assert rec.sender_jid == "alice@example.com"
    ingestor.db.close()


def test_ignore_jids_and_patterns(tmp_path: Path) -> None:
    ingestor = make_ingestor(tmp_path)
    assert ingestor._normalize_direct(
        fake_message("hi", "bot@example.com"), "incoming"
    ) is None
    assert ingestor._normalize_direct(
        fake_message("!command from bob", "bob@example.com"), "incoming"
    ) is None
    assert ingestor._normalize_direct(
        fake_message("normal chat", "bob@example.com"), "incoming"
    ) is not None
    ingestor.db.close()


def test_self_loop_filtered(tmp_path: Path) -> None:
    ingestor = make_ingestor(tmp_path)
    assert ingestor._normalize_direct(
        fake_message("echo", "alice@example.com"), "incoming"
    ) is None
    ingestor.db.close()


def test_empty_body_filtered(tmp_path: Path) -> None:
    ingestor = make_ingestor(tmp_path)
    assert ingestor._normalize_direct(
        fake_message("   ", "bob@example.com"), "incoming"
    ) is None
    ingestor.db.close()


def test_flood_guard(tmp_path: Path) -> None:
    ingestor = make_ingestor(tmp_path)
    stored = 0
    for i in range(250):
        msg = fake_message(f"spam {i}", "noisy@example.com", msg_id=f"s{i}")
        rec = ingestor._normalize_direct(msg, "incoming")
        if rec is not None:
            stored += 1
    assert stored < 250
    assert ingestor.flood_dropped > 0
    ingestor.db.close()


def test_timestamp_extraction() -> None:
    fallback = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
    msg = fake_message("x", "bob@example.com",
                       timestamp_attr="2026-10-10T10:30:00.000+02:00")
    ts = extract_stanza_timestamp(msg, fallback)
    assert ts.tzinfo is not None
    assert ts.hour == 8 and ts.minute == 30  # converted to UTC
    msg2 = fake_message("x", "bob@example.com")
    assert extract_stanza_timestamp(msg2, fallback) == fallback
    msg3 = fake_message("x", "bob@example.com", timestamp_attr="garbage")
    assert extract_stanza_timestamp(msg3, fallback) == fallback


def test_chunk_text() -> None:
    text = "line one\n\n" + ("x" * 1000)
    chunks = _chunk_text(text, 400)
    assert all(len(c) <= 400 for c in chunks)
    assert "".join(chunks).replace("\n", "").count("x") == 1000
    assert _chunk_text("", 100) == [""]
