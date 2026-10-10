"""Markdown and JSON export of summary reports."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from ..models import Report


def report_to_markdown(report: Report, generator: str = "xmpp-chat-summary") -> str:
    period = report.summary_period
    now = datetime.now(timezone.utc).isoformat()
    lines: list[str] = [
        "---",
        f"generated: {now}",
        f"period_start: {period.start}",
        f"period_end: {period.end}",
        f"generator: {generator}",
        "---",
        "",
        "# Chat Digest",
        "",
    ]
    if not report.rooms:
        lines.append("_No notable activity in this time range._")
        lines.append("")
    for room in report.rooms:
        lines.append(f"## {room.room_name or room.room_jid}")
        lines.append("")
        lines.append(f"_{room.room_jid}_")
        lines.append("")
        if room.executive_summary:
            lines.append(room.executive_summary.strip())
            lines.append("")
        if room.action_items:
            lines.append("### Action items")
            lines.append("")
            for item in room.action_items:
                assignee = item.assignee or "unassigned"
                lines.append(f"- [ ] **{assignee}**: {item.task}")
            lines.append("")
        if room.mentions_and_questions:
            lines.append("### Mentions & questions")
            lines.append("")
            for mention in room.mentions_and_questions:
                lines.append(f"- {mention}")
            lines.append("")
        if room.decisions:
            lines.append("### Decisions")
            lines.append("")
            for decision in room.decisions:
                lines.append(f"- {decision}")
            lines.append("")
        if room.links:
            lines.append("### Links")
            lines.append("")
            for link in room.links:
                lines.append(f"- {link}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def report_to_json(report: Report) -> str:
    return json.dumps(report.model_dump(), indent=2, ensure_ascii=False)


def _unique_path(directory: Path, stem: str) -> Path:
    candidate = directory / f"{stem}.md"
    counter = 1
    while candidate.exists():
        candidate = directory / f"{stem}-{counter}.md"
        counter += 1
    return candidate


def save_markdown(
    report: Report, directory: Path, date: datetime | None = None
) -> Path:
    """Write the report to ``<directory>/YYYY-MM-DD.md`` (deduplicated)."""
    directory = directory.expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = (date or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    path = _unique_path(directory, stamp)
    path.write_text(report_to_markdown(report), encoding="utf-8")
    return path
