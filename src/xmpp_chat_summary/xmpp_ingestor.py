"""Live XMPP ingestion: connection, Message Carbons, MAM sync, MUC monitoring.

Uses slixmpp (1.8.x). Plugins of interest:
- ``xep_0280`` (Message Carbons) -> events ``carbon_received`` / ``carbon_sent``
- ``xep_0313`` (MAM) -> ``iterate()`` with XEP-0059 RSM pagination
- ``xep_0045`` (MUC) -> ``join_muc()`` + ``message_groupchat`` event
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Literal

from slixmpp import JID, ClientXMPP
from slixmpp.plugins import xep_0082

from .config import Config
from .database import Database
from .models import MessageRecord

log = logging.getLogger(__name__)

NS_MAM_STORE = "urn:xmpp:mam:2#message"
FLOOD_WINDOW_SECONDS = 60
FLOOD_THRESHOLD = 200
MAX_XMPP_REPLY_CHARS = 450


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def extract_stanza_timestamp(msg, fallback: datetime) -> datetime:
    """Pull the XEP-0082 ``timestamp`` attribute off a stanza, if present."""
    xml = getattr(msg, "xml", None)
    if xml is None:
        return fallback
    raw = xml.get("timestamp")
    if not raw:
        return fallback
    try:
        return _utc(xep_0082.parse(raw))
    except (ValueError, AttributeError):
        return fallback


class XmppIngestor:
    """Async XMPP client that normalizes and stores chat messages."""

    def __init__(
        self,
        config: Config,
        db: Database,
        on_summary_requested: Callable[[], Awaitable[str]] | None = None,
    ):
        self.config = config
        self.db = db
        self.on_summary_requested = on_summary_requested
        self.client = ClientXMPP(config.xmpp.jid, config.xmpp.password)
        self._session_ready = asyncio.Event()
        self._reconnecting = False
        self._running = False
        self._ignore_patterns = [re.compile(p) for p in config.xmpp.ignore_patterns]
        self._ignore_jids = {j.lower() for j in config.xmpp.ignore_jids}
        self._flood_windows: dict[str, deque] = {}
        self.flood_dropped = 0
        self.connected = False
        self._background: set[asyncio.Future] = set()

        client = self.client
        client.add_event_handler("session_start", self._on_session_start)
        client.add_event_handler("connected", self._on_connected)
        client.add_event_handler("disconnected", self._on_disconnected)
        client.add_event_handler("error", self._on_error)
        client.add_event_handler("carbon_received", self._on_carbon_received)
        client.add_event_handler("carbon_sent", self._on_carbon_sent)
        client.add_event_handler("message_chat", self._on_message_chat)
        client.add_event_handler("message_groupchat", self._on_message_groupchat)

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    @property
    def bare_jid(self) -> str:
        return self.config.xmpp.bare_jid

    def _connect(self) -> None:
        address = (self.config.xmpp.hostname, self.config.xmpp.port)
        log.info("Connecting to XMPP server %s as %s", address, self.config.xmpp.jid)
        self.client.connect(address, use_ssl=self.config.xmpp.use_ssl)

    async def start(self, timeout: float = 60.0) -> None:
        """Connect and wait until the session is bound."""
        self._running = True
        self._session_ready.clear()
        self._connect()
        await asyncio.wait_for(self._session_ready.wait(), timeout=timeout)
        log.info("XMPP session established as %s", self.client.boundjid)

    async def stop(self) -> None:
        self._running = False
        try:
            self.client.disconnect()
        except Exception:
            log.debug("Error during disconnect", exc_info=True)

    def _on_connected(self, *args) -> None:
        log.info("XMPP stream connected")

    def _on_session_start(self, *args) -> None:
        self.connected = True
        self._reconnecting = False
        self.client.send_presence()
        try:
            self.client.plugin["xep_0280"].enable()
            log.info("Message Carbons enabled")
        except Exception:
            log.warning("Could not enable Message Carbons", exc_info=True)
        for room in self.config.xmpp.muc_rooms:
            try:
                self.client.plugin["xep_0045"].join_muc(
                    JID(room.jid), room.nickname, maxhistory="0"
                )
                self.db.upsert_chat(room.jid, None, "muc", 1)
                log.info("Joined MUC room %s", room.jid)
            except Exception:
                log.warning("Could not join MUC room %s", room.jid, exc_info=True)

        self._session_ready.set()

    def _spawn(self, coro) -> None:
        """Run a background coroutine and keep a reference to the task."""
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _on_disconnected(self, *args) -> None:
        self.connected = False
        log.warning("XMPP stream disconnected")

    def _on_error(self, error) -> None:
        self.connected = False
        message = getattr(error, "message", str(error))
        log.warning("XMPP stream error: %s", message)
        if self._running and not self._reconnecting:
            self._schedule_reconnect()

    def _schedule_reconnect(self) -> None:
        """Auto-reconnect with exponential backoff."""
        self._reconnecting = True
        delay = 5.0
        max_delay = 600.0

        async def loop() -> None:
            nonlocal delay
            while self._running and self._reconnecting:
                await asyncio.sleep(delay)
                if not self._running:
                    return
                log.info("Attempting XMPP reconnection in (backoff %.0fs)", delay)
                try:
                    self.client.reconnect(wait=1.0)
                except Exception:
                    log.exception("Reconnect attempt failed")
                for _ in range(60):
                    await asyncio.sleep(1.0)
                    if self.connected:
                        return
                delay = min(delay * 2, max_delay)

        self._spawn(loop())

    # ------------------------------------------------------------------
    # Normalization, filtering, deduplication
    # ------------------------------------------------------------------

    def _should_ignore(self, jid: str, body: str) -> bool:
        if jid.lower() in self._ignore_jids:
            return True
        return any(p.search(body) for p in self._ignore_patterns)

    def _flood_check(self, chat_jid: str) -> bool:
        """Return True when the message should be dropped (bot flood guard)."""
        now = time.monotonic()
        window = self._flood_windows.setdefault(chat_jid, deque())
        window.append(now)
        while window and now - window[0] > FLOOD_WINDOW_SECONDS:
            window.popleft()
        if len(window) > FLOOD_THRESHOLD:
            self.flood_dropped += 1
            return True
        return False

    def _store_record(self, record: MessageRecord) -> bool:
        inserted = self.db.insert_message(record)
        if inserted:
            log.debug(
                "Stored %s message from %s (%s)",
                record.direction,
                record.chat_jid,
                record.sender_jid,
            )
        return inserted

    def _normalize_direct(
        self,
        msg,
        direction: Literal["incoming", "outgoing"],
        fallback_ts: datetime | None = None,
    ) -> MessageRecord | None:
        body = (msg.get("body") or "").strip()
        if not body:
            return None
        from_jid = JID(msg["from"] or "")
        to_jid = JID(msg["to"]) if msg.get("to") else None
        if direction == "incoming":
            if from_jid.bare == self.bare_jid:
                return None
            chat_jid = from_jid.bare
            sender_jid = from_jid.bare
        else:
            if to_jid is None or not to_jid.bare:
                return None
            chat_jid = to_jid.bare
            sender_jid = self.bare_jid
        if self._should_ignore(chat_jid, body):
            return None
        if self._flood_check(chat_jid):
            return None
        ts = extract_stanza_timestamp(msg, fallback_ts or datetime.now(timezone.utc))
        return MessageRecord(
            chat_jid=chat_jid,
            sender_jid=sender_jid,
            sender_nick=None,
            direction=direction,
            timestamp=_utc(ts),
            body=body,
            stanza_id=msg.get("id") or None,
        )

    def _normalize_muc(self, msg, fallback_ts: datetime | None = None) -> MessageRecord | None:
        body = (msg.get("body") or "").strip()
        if not body:
            return None
        from_jid = JID(msg["from"] or "")
        if not from_jid.resource:
            return None
        chat_jid = from_jid.bare
        nick = None
        try:
            nick = msg["muc"]["nick"] or from_jid.resource
        except (KeyError, TypeError):
            nick = from_jid.resource
        own_nick = self.config.xmpp.resource
        direction: Literal["incoming", "outgoing"] = "outgoing" if nick == own_nick else "incoming"
        sender_jid = self.bare_jid if direction == "outgoing" else chat_jid
        if self._should_ignore(chat_jid, body) or self._should_ignore(sender_jid, body):
            return None
        if self._flood_check(chat_jid):
            return None
        ts = extract_stanza_timestamp(msg, fallback_ts or datetime.now(timezone.utc))
        return MessageRecord(
            chat_jid=chat_jid,
            sender_jid=sender_jid,
            sender_nick=nick,
            direction=direction,
            timestamp=_utc(ts),
            body=body,
            stanza_id=msg.get("id") or None,
        )

    def _normalize_mam(self, msg, fallback_ts: datetime) -> MessageRecord | None:
        body = (msg.get("body") or "").strip()
        if not body:
            return None
        from_jid = JID(msg["from"] or "")
        to_jid = JID(msg["to"] or "")
        stanza_id = msg.get("id")
        store = msg.xml.find(f"{{{NS_MAM_STORE}}}store")
        if store is not None:
            id_el = store.find(f"{{{NS_MAM_STORE}}}id")
            if id_el is not None and id_el.text:
                stanza_id = id_el.text
        msg_type = msg.get("type") or "chat"
        if msg_type == "groupchat":
            chat_jid = from_jid.bare
            nick = from_jid.resource
            direction: Literal["incoming", "outgoing"] = (
                "outgoing" if nick == self.config.xmpp.resource else "incoming"
            )
            sender_jid = self.bare_jid if direction == "outgoing" else chat_jid
            if self._should_ignore(chat_jid, body):
                return None
            if self._flood_check(chat_jid):
                return None
            return MessageRecord(
                chat_jid=chat_jid,
                sender_jid=sender_jid,
                sender_nick=nick,
                direction=direction,
                timestamp=_utc(extract_stanza_timestamp(msg, fallback_ts)),
                body=body,
                stanza_id=stanza_id,
            )
        if from_jid.bare == self.bare_jid:
            direction = "outgoing"
            chat_jid = to_jid.bare or from_jid.bare
            sender_jid = self.bare_jid
        else:
            direction = "incoming"
            chat_jid = from_jid.bare
            sender_jid = from_jid.bare
        if self._should_ignore(chat_jid, body):
            return None
        if self._flood_check(chat_jid):
            return None
        return MessageRecord(
            chat_jid=chat_jid,
            sender_jid=sender_jid,
            sender_nick=None,
            direction=direction,
            timestamp=_utc(extract_stanza_timestamp(msg, fallback_ts)),
            body=body,
            stanza_id=stanza_id,
        )

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _on_carbon_received(self, msg) -> None:
        try:
            inner = msg["carbon_received"]
        except (KeyError, TypeError):
            return
        record = self._normalize_direct(inner, "incoming")
        if record:
            self._store_record(record)

    def _on_carbon_sent(self, msg) -> None:
        try:
            inner = msg["carbon_sent"]
        except (KeyError, TypeError):
            return
        record = self._normalize_direct(inner, "outgoing")
        if record:
            self._store_record(record)

    def _on_message_chat(self, msg) -> None:
        body = (msg.get("body") or "").strip()
        from_jid = JID(msg["from"] or "")
        if from_jid.bare == self.bare_jid and body.startswith("/"):
            self._handle_bot_command(msg, body)
            return
        record = self._normalize_direct(msg, "incoming")
        if record:
            self._store_record(record)

    def _on_message_groupchat(self, msg) -> None:
        record = self._normalize_muc(msg)
        if record:
            self._store_record(record)

    # ------------------------------------------------------------------
    # Bot commands (Phase 5.2)
    # ------------------------------------------------------------------

    def _handle_bot_command(self, msg, body: str) -> None:
        from_jid = JID(msg["from"] or "")
        if from_jid.bare != self.bare_jid:
            return
        parts = body.strip().split()
        command = parts[0].lower() if parts else ""
        try:
            if command == "/status":
                self._reply(from_jid, self._cmd_status())
            elif command == "/help":
                self._reply(
                    from_jid,
                    "Available commands:\n"
                    "/summary [today] - generate a digest of recent chats\n"
                    "/status - warehouse statistics\n"
                    "/catchup - re-sync the MAM archive\n"
                    "/help - show this message",
                )
            elif command == "/summary":
                if self.on_summary_requested is None:
                    self._reply(from_jid, "Summary is not available in this mode.")
                else:
                    self._reply(from_jid, "Generating summary, this may take a while...")
                    self._spawn(self._async_summary_reply(from_jid))
            elif command == "/catchup":
                self._spawn(self._async_catchup_reply(from_jid))
            else:
                self._reply(from_jid, f"Unknown command: {command}. Try /help.")
        except Exception:
            log.exception("Bot command failed: %s", body)
            self._reply(from_jid, f"Command failed: {command}. See server logs.")

    def _reply(self, to_jid: JID, text: str) -> None:
        for chunk in _chunk_text(text, MAX_XMPP_REPLY_CHARS):
            self.client.send_message(to_jid, chunk, mtype="chat")

    def _cmd_status(self) -> str:
        stats = self.db.stats()
        return (
            f"Connected: {self.connected}\n"
            f"Messages stored: {stats['messages']} "
            f"({stats['processed']} processed)\n"
            f"Chats: {stats['chats']}\n"
            f"First message: {stats['first_message'] or 'n/a'}\n"
            f"Last message: {stats['last_message'] or 'n/a'}\n"
            f"Flood-filtered: {self.flood_dropped}"
        )

    async def _async_catchup_reply(self, to_jid: JID) -> None:
        try:
            last = self.db.last_timestamp()
            since = last or datetime.now(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            inserted, dup = await self.sync_mam(since=since)
            self._reply(to_jid, f"Catch-up sync done: {inserted} new, {dup} duplicates.")
        except Exception:
            log.exception("Bot /catchup command failed")
            self._reply(to_jid, "Catch-up sync failed. See server logs.")

    async def _async_summary_reply(self, to_jid: JID) -> None:
        try:
            text = await self.on_summary_requested()  # type: ignore[misc]
            self._reply(to_jid, text)
        except Exception:
            log.exception("Bot /summary command failed")
            self._reply(to_jid, "Summary generation failed. See server logs.")

    # ------------------------------------------------------------------
    # MAM synchronization (XEP-0313 + XEP-0059)
    # ------------------------------------------------------------------

    async def sync_mam(
        self,
        since: datetime,
        until: datetime | None = None,
        room_jid: str | None = None,
        limit: int | None = None,
    ) -> tuple[int, int]:
        """Pull archived messages from the server into the warehouse.

        With ``room_jid`` set, queries that room's (or contact's) archive;
        otherwise queries the user's own archive. Returns
        ``(inserted, duplicates)``.
        """
        if not self.connected:
            raise RuntimeError("Not connected to the XMPP server")
        until = _utc(until or datetime.now(timezone.utc))
        since = _utc(since)
        mam = self.client.plugin["xep_0313"]
        if room_jid and "@conference." in room_jid:
            query_jid: JID | None = JID(room_jid)
            with_jid: JID | None = None
        elif room_jid:
            query_jid = None
            with_jid = JID(room_jid)
        else:
            query_jid = None
            with_jid = None
        inserted = duplicates = 0
        target = room_jid or "own archive"
        log.info("MAM sync starting for %s (%s -> %s)", target, since, until)
        try:
            async for msg in mam.iterate(
                jid=query_jid,
                start=since,
                end=until,
                with_jid=with_jid,
                total=limit,
            ):
                record = self._normalize_mam(msg, until)
                if record is None:
                    continue
                if self.db.insert_message(record):
                    inserted += 1
                else:
                    duplicates += 1
        except Exception:
            log.exception("MAM sync for %s failed (partial results kept)", target)
        log.info(
            "MAM sync for %s finished: %d inserted, %d duplicates",
            target,
            inserted,
            duplicates,
        )
        return inserted, duplicates

    async def sync_all(
        self,
        since: datetime,
        until: datetime | None = None,
        room_jid: str | None = None,
    ) -> tuple[int, int]:
        """Sync all monitored rooms plus the direct archive (or one room)."""
        total_inserted = total_dup = 0
        rooms = [room_jid] if room_jid else [r.jid for r in self.config.xmpp.muc_rooms]
        for room in rooms:
            ins, dup = await self.sync_mam(since, until, room_jid=room)
            total_inserted += ins
            total_dup += dup
        if room_jid is None:
            ins, dup = await self.sync_mam(since, until)
            total_inserted += ins
            total_dup += dup
        return total_inserted, total_dup


def _chunk_text(text: str, max_chars: int) -> list[str]:
    chunks: list[str] = []
    for para in text.split("\n\n"):
        while len(para) > max_chars:
            cut = para.rfind("\n", 0, max_chars)
            if cut < max_chars // 2:
                cut = max_chars
            chunks.append(para[:cut].rstrip())
            para = para[cut:].lstrip("\n")
        if para:
            if chunks and len(chunks[-1]) + len(para) + 1 <= max_chars:
                chunks[-1] += "\n" + para
            else:
                chunks.append(para)
    return chunks or [""]
