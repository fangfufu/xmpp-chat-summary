"""Shared fixtures."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xmpp_chat_summary.config import Config, LlmConfig, ScheduleConfig, StorageConfig, XmppConfig
from xmpp_chat_summary.database import Database
from xmpp_chat_summary.models import MessageRecord


@pytest.fixture
def sample_config(tmp_path: Path) -> Config:
    return Config(
        xmpp=XmppConfig(
            jid="alice@example.com/summarizer",
            password="secret",
            user_primary_jid="alice@example.com",
            muc_rooms=[],
        ),
        llm=LlmConfig(
            base_url="http://localhost:9999/v1",
            max_context_tokens=4096,
        ),
        storage=StorageConfig(database_path=str(tmp_path / "messages.db")),
        schedule=ScheduleConfig(),
    )


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "messages.db")
    yield database
    database.close()


def make_record(
    chat_jid: str = "bob@example.com",
    body: str = "hello world",
    offset_minutes: int = 0,
    stanza_id: str | None = None,
    direction: str = "incoming",
    sender: str | None = None,
    nick: str | None = None,
) -> MessageRecord:
    from datetime import datetime, timedelta, timezone

    return MessageRecord(
        chat_jid=chat_jid,
        sender_jid=sender or chat_jid,
        sender_nick=nick,
        direction=direction,  # type: ignore[arg-type]
        timestamp=datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
        + timedelta(minutes=offset_minutes),
        body=body,
        stanza_id=stanza_id,
    )
