"""Tests for prompt building and structured output parsing."""

from __future__ import annotations

import json

from conftest import make_record
from xmpp_chat_summary.llm.prompts import (
    SYSTEM_PROMPT,
    extract_json_object,
    format_transcript,
    parse_report,
)
from xmpp_chat_summary.models import Report


def test_format_transcript() -> None:
    records = [
        make_record(chat_jid="bob@example.com", body="hello", offset_minutes=0),
        make_record(
            chat_jid="team@conference.example.com",
            body="world",
            offset_minutes=10,
            nick="Alice",
        ),
    ]
    transcript = format_transcript(records)
    lines = transcript.split("\n")
    assert lines[0] == "[2026-10-10 12:00] <bob>: hello"
    assert lines[1] == "[2026-10-10 12:10] <Alice>: world"


def test_system_prompt_mentions_user() -> None:
    prompt = SYSTEM_PROMPT.format(user_name="alice")
    assert "alice" in prompt
    assert "Executive Summary" in prompt


def test_parse_strict_json() -> None:
    payload = {
        "summary_period": {"start": "2026-10-10T00:00:00Z", "end": "2026-10-10T23:59:59Z"},
        "rooms": [
            {
                "room_jid": "team@conference.example.com",
                "room_name": "Team",
                "executive_summary": "Deployed staging.",
                "action_items": [{"assignee": "Alice", "task": "Update ticket"}],
                "mentions_and_questions": ["Bob asked Alice about the deploy."],
                "decisions": ["Staging is stable."],
                "links": ["https://example.com/42"],
            }
        ],
    }
    report = parse_report(json.dumps(payload))
    assert isinstance(report, Report)
    assert report.rooms[0].room_name == "Team"
    assert report.rooms[0].action_items[0].assignee == "Alice"
    assert report.rooms[0].links == ["https://example.com/42"]


def test_parse_fenced_json() -> None:
    payload = {"rooms": [{"room_jid": "x@example.com", "executive_summary": "ok"}]}
    text = "Here is the summary:\n```json\n" + json.dumps(payload) + "\n```\nHope that helps!"
    report = parse_report(text)
    assert report.rooms[0].executive_summary == "ok"


def test_parse_embedded_json() -> None:
    payload = {"rooms": [{"room_jid": "y@example.com", "executive_summary": "embedded"}]}
    text = f"Sure! {json.dumps(payload)} let me know."
    report = parse_report(text)
    assert report.rooms[0].executive_summary == "embedded"


def test_parse_plain_markdown_fallback() -> None:
    text = "## Summary\nThe team shipped the feature.\n\n- Alice: test it"
    report = parse_report(text, room_jid="z@example.com", room_name="Z")
    assert len(report.rooms) == 1
    assert report.rooms[0].room_jid == "z@example.com"
    assert "shipped the feature" in report.rooms[0].executive_summary


def test_parse_garbage_fallback() -> None:
    report = parse_report("??? no json here ???", room_jid="w@example.com")
    assert report.rooms[0].executive_summary == "??? no json here ???"
    assert extract_json_object("no braces") is None


def test_extract_json_object() -> None:
    assert extract_json_object('{"a": 1}') == '{"a": 1}'
    assert extract_json_object('noise {"a": {"b": 2}} tail') == '{"a": {"b": 2}}'
