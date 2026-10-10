"""Tests for human-friendly time parsing and Markdown/JSON export."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from xmpp_chat_summary.delivery.markdown import (
    report_to_json,
    report_to_markdown,
    save_markdown,
)
from xmpp_chat_summary.models import (
    ActionItem,
    Report,
    RoomSummary,
    SummaryPeriod,
)
from xmpp_chat_summary.times import parse_time, parse_time_range

NOW = datetime(2026, 10, 10, 15, 0, 0, tzinfo=timezone.utc)


def test_parse_relative() -> None:
    assert parse_time("12 hours ago", NOW) == NOW - timedelta(hours=12)
    assert parse_time("30 minutes ago", NOW) == NOW - timedelta(minutes=30)
    assert parse_time("2 days ago", NOW) == NOW - timedelta(days=2)
    assert parse_time("1 week ago", NOW) == NOW - timedelta(weeks=1)


def test_parse_keywords() -> None:
    assert parse_time("now", NOW) == NOW
    assert parse_time("today", NOW) == datetime(2026, 10, 10, tzinfo=timezone.utc)
    assert parse_time("yesterday", NOW) == datetime(2026, 10, 9, tzinfo=timezone.utc)


def test_parse_iso() -> None:
    assert (
        parse_time("2026-09-23 00:00:00", NOW)
        == datetime(2026, 9, 23, tzinfo=timezone.utc)
    )
    assert (
        parse_time("2026-09-23T00:00:00Z", NOW)
        == datetime(2026, 9, 23, tzinfo=timezone.utc)
    )
    assert (
        parse_time("2026-09-23T02:00:00+02:00", NOW)
        == datetime(2026, 9, 23, tzinfo=timezone.utc)
    )


def test_parse_invalid() -> None:
    with pytest.raises(ValueError):
        parse_time("definitely not a date", NOW)


def test_parse_time_range_defaults_and_validation() -> None:
    since, until = parse_time_range(None, None, now=NOW)
    assert (until - since) == timedelta(hours=24)
    with pytest.raises(ValueError):
        parse_time_range("now", "yesterday", now=NOW)
    since, until = parse_time_range("12 hours ago", None, now=NOW)
    assert (until - since) == timedelta(hours=12)


def sample_report() -> Report:
    return Report(
        summary_period=SummaryPeriod(
            start="2026-10-10T00:00:00Z", end="2026-10-10T23:59:59Z"
        ),
        rooms=[
            RoomSummary(
                room_jid="team@conference.example.com",
                room_name="Team",
                executive_summary="Shipped the staging deploy.",
                action_items=[ActionItem(assignee="Alice", task="Update ticket")],
                mentions_and_questions=["Bob pinged Alice about the deploy."],
                decisions=["Staging migration verified."],
                links=["https://example.com/42"],
            )
        ],
    )


def test_report_to_markdown_structure() -> None:
    md = report_to_markdown(sample_report())
    assert md.startswith("---")
    assert "period_start: 2026-10-10T00:00:00Z" in md
    assert "## Team" in md
    assert "- [ ] **Alice**: Update ticket" in md
    assert "- Bob pinged Alice about the deploy." in md
    assert "- https://example.com/42" in md


def test_report_to_json_roundtrip() -> None:
    report = sample_report()
    parsed = Report.model_validate_json(report_to_json(report))
    assert parsed == report


def test_save_markdown_deduplicates(tmp_path) -> None:
    report = sample_report()
    first = save_markdown(report, tmp_path, date=NOW)
    second = save_markdown(report, tmp_path, date=NOW)
    assert first.name == "2026-10-10.md"
    assert second.name == "2026-10-10-1.md"
    assert first.exists() and second.exists()


def test_empty_report_markdown() -> None:
    md = report_to_markdown(Report())
    assert "No notable activity" in md
