"""Summarization pipeline: warehouse -> clustering -> map-reduce -> Report."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from .config import Config
from .database import Database
from .llm import LLMClient
from .llm.chunking import cluster_by_chat, split_by_token_budget
from .llm.prompts import (
    JSON_SCHEMA,
    PARTIAL_PROMPT,
    REDUCE_PROMPT,
    SYSTEM_PROMPT,
    USER_PROMPT,
    format_transcript,
    parse_report,
)
from .models import MessageRecord, Report, RoomSummary, SummaryPeriod

log = logging.getLogger(__name__)

PROMPT_OVERHEAD_TOKENS = 400


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class Summarizer:
    """Orchestrates the LLM summarization of stored messages."""

    def __init__(self, config: Config, db: Database, llm: LLMClient):
        self.config = config
        self.db = db
        self.llm = llm
        self.user_name = self._resolve_user_name()

    def _resolve_user_name(self) -> str:
        primary = self.config.xmpp.user_primary_jid or self.config.xmpp.bare_jid
        return primary.split("@")[0]

    async def summarize_range(
        self, since: datetime, until: datetime
    ) -> Report:
        """Summarize all stored messages within ``[since, until]``."""
        log.info("Summarizing messages from %s to %s", _iso(since), _iso(until))
        records = self.db.query_messages(
            since=since,
            until=until,
            limit=self.config.schedule.max_messages_per_run,
        )
        if not records:
            log.info("No messages in range; nothing to summarize")
            return Report(
                summary_period=SummaryPeriod(start=_iso(since), end=_iso(until))
            )
        log.info("Summarizing %d messages across %d chats",
                 len(records), len(cluster_by_chat(records)))
        clusters = cluster_by_chat(records)
        rooms: list[RoomSummary] = []
        for chat_jid, messages in sorted(clusters.items()):
            room_name = self.db.get_chat_name(chat_jid) or chat_jid
            try:
                room_summary = await self._summarize_chat(chat_jid, room_name, messages)
            except Exception:
                log.exception("Failed to summarize chat %s", chat_jid)
                continue
            if room_summary is not None:
                rooms.append(room_summary)
        return Report(
            summary_period=SummaryPeriod(start=_iso(since), end=_iso(until)),
            rooms=rooms,
        )

    async def _summarize_chat(
        self, chat_jid: str, room_name: str, messages: list[MessageRecord]
    ) -> RoomSummary:
        reserved = PROMPT_OVERHEAD_TOKENS + self.config.llm.max_output_tokens
        chunks = split_by_token_budget(
            messages, self.config.llm.max_context_tokens, reserved
        )
        if len(chunks) == 1:
            return await self._single_pass(chat_jid, room_name, messages)
        log.info(
            "Chat %s exceeds context window; using map-reduce over %d slices",
            chat_jid,
            len(chunks),
        )
        return await self._map_reduce(chat_jid, room_name, chunks)

    async def _single_pass(
        self, chat_jid: str, room_name: str, messages: list[MessageRecord]
    ) -> RoomSummary:
        system = SYSTEM_PROMPT.format(user_name=self.user_name)
        user = USER_PROMPT.format(
            room_name=room_name,
            room_jid=chat_jid,
            user_name=self.user_name,
            period="stored range",
            transcript=format_transcript(messages),
            schema=JSON_SCHEMA,
        )
        raw = await self.llm.chat([{"role": "system", "content": system},
                                   {"role": "user", "content": user}],
                                  json_mode=True)
        report = parse_report(raw, room_jid=chat_jid, room_name=room_name)
        return self._coerce_room(chat_jid, room_name, report)

    async def _map_reduce(
        self, chat_jid: str, room_name: str, chunks: list[list[MessageRecord]]
    ) -> RoomSummary:
        system = SYSTEM_PROMPT.format(user_name=self.user_name)
        partials: list[str] = []
        for index, chunk in enumerate(chunks, start=1):
            user = PARTIAL_PROMPT.format(
                room_name=room_name,
                room_jid=chat_jid,
                index=index,
                total=len(chunks),
                user_name=self.user_name,
                transcript=format_transcript(chunk),
            )
            log.info("Map step %d/%d for %s", index, len(chunks), chat_jid)
            partial = await self.llm.chat(
                [{"role": "system", "content": system},
                 {"role": "user", "content": user}]
            )
            partials.append(partial)
        combined = "\n\n--- partial digest boundary ---\n\n".join(partials)
        user = REDUCE_PROMPT.format(
            total=len(partials),
            room_name=room_name,
            room_jid=chat_jid,
            user_name=self.user_name,
            partials=combined,
            schema=JSON_SCHEMA,
        )
        raw = await self.llm.chat([{"role": "system", "content": system},
                                   {"role": "user", "content": user}],
                                  json_mode=True)
        report = parse_report(raw, room_jid=chat_jid, room_name=room_name)
        return self._coerce_room(chat_jid, room_name, report)

    @staticmethod
    def _coerce_room(chat_jid: str, room_name: str, report: Report) -> RoomSummary:
        room = report.rooms[0] if report.rooms else RoomSummary()
        room.room_jid = chat_jid
        if not room.room_name:
            room.room_name = room_name
        if not room.executive_summary and not room.action_items \
                and not room.mentions_and_questions and not room.decisions:
            room.executive_summary = "(no notable activity)"
        return room
