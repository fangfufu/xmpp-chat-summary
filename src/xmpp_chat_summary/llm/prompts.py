"""Prompt templates, transcript formatting, and structured output parsing."""

from __future__ import annotations

import json
import re

from ..models import MessageRecord, Report, RoomSummary, SummaryPeriod

SYSTEM_PROMPT = """You are an intelligent executive assistant analyzing XMPP chat logs.
Your objective is to provide a concise, factual summary of conversations, highlighting:
1. Executive Summary: What happened in 2-3 sentences.
2. Action Items: Clear tasks assigned or agreed upon (specify who is responsible).
3. Questions & Mentions: Direct inquiries or requests addressed to {user_name}.
4. Decisions & Links: Important conclusions, agreements, or shared URLs.

Ignore casual chit-chat, automated bot notifications, and greetings.
Be neutral, objective, and do not hallucinate details not present in the logs."""

JSON_SCHEMA = """{
  "summary_period": {"start": "<ISO 8601>", "end": "<ISO 8601>"},
  "rooms": [
    {
      "room_jid": "<room or contact JID>",
      "room_name": "<display name>",
      "executive_summary": "<2-3 sentences>",
      "action_items": [{"assignee": "<name>", "task": "<task>"}],
      "mentions_and_questions": ["<each item as a short sentence>"],
      "decisions": ["<each decision as a short sentence>"],
      "links": ["<url>"]
    }
  ]
}"""

USER_PROMPT = """Summarize the following conversation from "{room_name}" ({room_jid}).
The user to watch for mentions is "{user_name}".
Time range: {period}.

Conversation:
{transcript}

Respond with ONLY a JSON object matching exactly this schema:
{schema}"""

PARTIAL_PROMPT = """Summarize the following slice of the conversation from "{room_name}" ({room_jid}).
This is part {index} of {total} slices that will be combined later.
The user to watch for mentions is "{user_name}".

Conversation slice:
{transcript}

Produce a concise structured digest in plain text with these sections:
- Summary: what happened
- Decisions: conclusions or agreements
- Action Items: "Assignee: task" per line
- Questions & Mentions: anything addressed to {user_name}
- Links: any URLs shared"""

REDUCE_PROMPT = """You are given {total} partial digests of the conversation from "{room_name}" ({room_jid}), in chronological order.
The user to watch for mentions is "{user_name}".

{partials}

Synthesize these into the final summary. Respond with ONLY a JSON object matching exactly this schema:
{schema}"""


def format_transcript(records: list[MessageRecord]) -> str:
    """Render messages chronologically with speaker labels.

    Format: ``[YYYY-MM-DD HH:MM] <Sender>: body``
    """
    lines = []
    for rec in records:
        label = rec.sender_nick or rec.sender_jid.split("@")[0] or rec.sender_jid
        ts = rec.timestamp.strftime("%Y-%m-%d %H:%M")
        lines.append(f"[{ts}] <{label}>: {rec.body}")
    return "\n".join(lines)


def _strip_code_fence(text: str) -> str:
    text = text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if match:
        return match.group(1)
    return text


def extract_json_object(text: str) -> str | None:
    """Pull the outermost JSON object out of a model response."""
    text = _strip_code_fence(text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    return text[start : end + 1]


def parse_report(
    text: str,
    room_jid: str = "",
    room_name: str = "",
) -> Report:
    """Parse an LLM response into a :class:`Report`.

    Tries strict JSON first, then extracts an embedded JSON object, and
    finally falls back to wrapping plain Markdown as a single-room report.
    """
    candidate = extract_json_object(text)
    if candidate is not None:
        try:
            data = json.loads(candidate)
            report = Report.model_validate(data)
            if report.rooms:
                return report
        except (json.JSONDecodeError, ValueError):
            pass
    # Fallback: treat the response as a free-form Markdown summary.
    cleaned = _strip_code_fence(text).strip()
    if not cleaned:
        cleaned = "(empty summary)"
    return Report(
        summary_period=SummaryPeriod(),
        rooms=[
            RoomSummary(
                room_jid=room_jid,
                room_name=room_name,
                executive_summary=cleaned,
            )
        ],
    )
