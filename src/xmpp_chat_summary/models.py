"""Data contracts: normalized warehouse records and structured LLM output."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


@dataclass
class MessageRecord:
    """A normalized chat message, as stored in the local warehouse."""

    chat_jid: str
    sender_jid: str
    direction: Literal["incoming", "outgoing"]
    timestamp: datetime
    body: str
    stanza_id: str | None = None
    sender_nick: str | None = None
    raw_payload: dict | None = field(default=None)
    row_id: int | None = None

    def content_hash(self) -> str:
        """Stable XEP-0359 fallback identifier derived from content."""
        canonical = "|".join(
            (
                self.chat_jid,
                self.sender_jid,
                self.timestamp.isoformat(),
                self.body,
            )
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @property
    def dedup_id(self) -> str:
        """XEP-0359 stanza-id when present, otherwise the content hash."""
        return self.stanza_id or f"hash:{self.content_hash()}"


class SummaryPeriod(BaseModel):
    start: str = ""
    end: str = ""


class ActionItem(BaseModel):
    assignee: str = ""
    task: str = ""


class RoomSummary(BaseModel):
    room_jid: str = ""
    room_name: str = ""
    executive_summary: str = ""
    action_items: list[ActionItem] = Field(default_factory=list)
    mentions_and_questions: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)


class Report(BaseModel):
    """Structured output of the summarization pipeline."""

    summary_period: SummaryPeriod = Field(default_factory=SummaryPeriod)
    rooms: list[RoomSummary] = Field(default_factory=list)

    def all_action_items(self) -> list[tuple[str, ActionItem]]:
        out: list[tuple[str, ActionItem]] = []
        for room in self.rooms:
            for item in room.action_items:
                out.append((room.room_name or room.room_jid, item))
        return out

    def all_mentions(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for room in self.rooms:
            for mention in room.mentions_and_questions:
                out.append((room.room_name or room.room_jid, mention))
        return out
