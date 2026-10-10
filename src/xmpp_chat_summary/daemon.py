"""Daemon mode: live Carbons listening, scheduled summaries, MAM verification."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from datetime import datetime, timedelta, timezone

import pytz

from .config import Config
from .database import Database
from .delivery import report_to_markdown, save_markdown
from .delivery.xmpp_send import send_xmpp_digest
from .llm import LLMClient, LLMError
from .models import Report
from .summarizer import Summarizer
from .xmpp_ingestor import XmppIngestor

log = logging.getLogger(__name__)

SCHEDULE_STATE_KEY = "last_daily_summary_run"
RETRY_BACKOFFS = [30, 60, 120, 300, 600]
RETRY_MAX_WAIT = 900


class Daemon:
    """Runs the ingestor and the daily summary scheduler."""

    def __init__(self, config: Config, db: Database):
        self.config = config
        self.db = db
        self.llm = LLMClient(config.llm)
        self.summarizer = Summarizer(config, db, self.llm)
        self.ingestor = XmppIngestor(
            config, db, on_summary_requested=self._on_bot_summary
        )
        self._stop_event = asyncio.Event()
        self.tz = pytz.timezone(config.schedule.time_zone)

    async def _on_bot_summary(self) -> str:
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        report = await self.summarizer.summarize_range(
            since, datetime.now(timezone.utc)
        )
        return report_to_markdown(report)

    def _next_summary_time(self, now: datetime) -> datetime:
        hour, minute = (int(x) for x in self.config.schedule.daily_summary_time.split(":"))
        local_now = now.astimezone(self.tz)
        candidate = local_now.replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        if candidate <= local_now:
            candidate += timedelta(days=1)
        return candidate.astimezone(timezone.utc)

    def _summary_range(self, now: datetime) -> tuple[datetime, datetime]:
        raw = self.db.get_meta(SCHEDULE_STATE_KEY)
        if raw:
            try:
                start = datetime.fromisoformat(raw)
                if start.tzinfo is None:
                    start = start.replace(tzinfo=timezone.utc)
                return start, now
            except ValueError:
                pass
        return now - timedelta(hours=24), now

    async def _run_daily_summary(self) -> None:
        """Run the daily summary with LLM-unavailability retry (Phase 5.1).

        Messages stay safe in the warehouse; we only retry the LLM step.
        """
        now = datetime.now(timezone.utc)
        since, until = self._summary_range(now)
        for attempt, backoff in enumerate([0, *RETRY_BACKOFFS, RETRY_MAX_WAIT]):
            if backoff:
                log.info(
                    "LLM retry in %ds (attempt %d) for daily summary",
                    backoff, attempt,
                )
                await asyncio.sleep(backoff)
            try:
                report = await self.summarizer.summarize_range(since, until)
            except LLMError as exc:
                log.error("Daily summary attempt %d failed: %s", attempt + 1, exc)
                continue
            except Exception:
                log.exception("Daily summary failed unexpectedly; not retrying")
                return
            await self._deliver(report)
            self.db.set_meta(SCHEDULE_STATE_KEY, until.isoformat())
            log.info("Daily summary delivered")
            return
        log.error(
            "Giving up on the daily summary for this cycle after %d attempts; "
            "it will be retried on the next schedule tick. Messages remain stored.",
            len(RETRY_BACKOFFS) + 2,
        )

    async def _deliver(self, report: Report) -> None:
        if self.config.schedule.save_to_markdown:
            path = save_markdown(
                report,
                self.config.schedule.expanded_markdown_dir,
                date=datetime.now(timezone.utc),
            )
            log.info("Saved Markdown digest to %s", path)
        if self.config.schedule.deliver_via_xmpp:
            text = report_to_markdown(report)
            await send_xmpp_digest(self.config, text)

    async def _periodic_sync(self) -> None:
        """Periodic MAM verification to catch anything Carbons missed."""
        last = self.db.last_timestamp()
        since = last or (datetime.now(timezone.utc) - timedelta(hours=24))
        try:
            inserted, dup = await self.ingestor.sync_all(
                since=since,
                until=datetime.now(timezone.utc),
            )
            log.info(
                "Periodic MAM verification: %d new, %d duplicates", inserted, dup
            )
        except Exception:
            log.exception("Periodic MAM verification failed")

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, self._stop_event.set)
        await self.ingestor.start()
        log.info("Daemon started; daily summaries at %s %s",
                 self.config.schedule.daily_summary_time,
                 self.config.schedule.time_zone)
        next_summary = self._next_summary_time(datetime.now(timezone.utc))
        next_sync = datetime.now(timezone.utc) + timedelta(
            minutes=self.config.schedule.sync_interval_minutes
        )
        try:
            while not self._stop_event.is_set():
                now = datetime.now(timezone.utc)
                if now >= next_summary:
                    try:
                        await self._run_daily_summary()
                    except Exception:
                        log.exception("Daily summary run crashed")
                    next_summary = self._next_summary_time(datetime.now(timezone.utc))
                if now >= next_sync:
                    await self._periodic_sync()
                    next_sync = datetime.now(timezone.utc) + timedelta(
                        minutes=self.config.schedule.sync_interval_minutes
                    )
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        self._stop_event.wait(), timeout=30.0
                    )
        finally:
            await self.ingestor.stop()
            await self.llm.close()
            log.info("Daemon stopped")
