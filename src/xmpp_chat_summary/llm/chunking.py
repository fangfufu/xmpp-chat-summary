"""Conversation clustering and hierarchical map-reduce chunking."""

from __future__ import annotations

from ..models import MessageRecord
from .prompts import format_transcript
from .tokens import HEADROOM_TOKENS, estimate_tokens


def cluster_by_chat(records: list[MessageRecord]) -> dict[str, list[MessageRecord]]:
    """Group messages by chat JID, sorted chronologically within each group."""
    clusters: dict[str, list[MessageRecord]] = {}
    for rec in records:
        clusters.setdefault(rec.chat_jid, []).append(rec)
    for chat_jid in clusters:
        clusters[chat_jid].sort(key=lambda r: r.timestamp)
    return clusters


def estimate_transcript_tokens(records: list[MessageRecord]) -> int:
    return estimate_tokens(format_transcript(records))


def split_by_token_budget(
    records: list[MessageRecord], max_context_tokens: int, reserved: int = 0
) -> list[list[MessageRecord]]:
    """Split a conversation into chronological slices that fit the budget.

    ``max_context_tokens`` is the model's full context window;
    ``reserved`` covers the system prompt, scaffolding, and expected
    output. Returns at least one slice (which may exceed the budget when a
    single message is longer than the entire window).
    """
    if not records:
        return []
    budget = max(64, max_context_tokens - reserved - HEADROOM_TOKENS)
    slices: list[list[MessageRecord]] = []
    current: list[MessageRecord] = []
    current_tokens = 0
    for rec in records:
        line_tokens = estimate_tokens(f"[{rec.timestamp:%Y-%m-%d %H:%M}] <x>: {rec.body}") + 2
        if current and current_tokens + line_tokens > budget:
            slices.append(current)
            current = []
            current_tokens = 0
        current.append(rec)
        current_tokens += line_tokens
    if current:
        slices.append(current)
    return slices
