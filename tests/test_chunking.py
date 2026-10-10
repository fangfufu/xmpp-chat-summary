"""Tests for token estimation and the chunking pipeline."""

from __future__ import annotations

from conftest import make_record
from xmpp_chat_summary.llm.chunking import (
    cluster_by_chat,
    estimate_transcript_tokens,
    split_by_token_budget,
)
from xmpp_chat_summary.llm.tokens import estimate_tokens


def test_estimate_tokens_basic() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("x") == 1
    assert estimate_tokens("a" * 80) == 20
    assert estimate_tokens("a" * 4000) == 1000


def test_cluster_by_chat() -> None:
    a1 = make_record(chat_jid="a@example.com", body="a1", offset_minutes=5)
    a2 = make_record(chat_jid="a@example.com", body="a2", offset_minutes=1)
    b1 = make_record(chat_jid="b@example.com", body="b1", offset_minutes=0)
    clusters = cluster_by_chat([a1, a2, b1])
    assert set(clusters) == {"a@example.com", "b@example.com"}
    assert [r.body for r in clusters["a@example.com"]] == ["a2", "a1"]
    assert [r.body for r in clusters["b@example.com"]] == ["b1"]


def test_split_single_chunk_fits() -> None:
    records = [make_record(body="short", offset_minutes=i) for i in range(10)]
    slices = split_by_token_budget(records, max_context_tokens=4096)
    assert len(slices) == 1
    assert len(slices[0]) == 10


def test_split_multiple_chunks() -> None:
    records = [
        make_record(body="word " * 100, offset_minutes=i) for i in range(50)
    ]
    total = estimate_transcript_tokens(records)
    assert total > 200
    slices = split_by_token_budget(records, max_context_tokens=1000)
    assert len(slices) > 1
    # All messages preserved, in order
    flat = [r.body for s in slices for r in s]
    assert flat == [r.body for r in records]
    # Chronological order preserved within and across slices
    timestamps = [r.timestamp for s in slices for r in s]
    assert timestamps == sorted(timestamps)
    # Each slice (except possibly a single oversized message) fits budget
    for s in slices:
        assert estimate_transcript_tokens(s) <= 1000 or len(s) == 1


def test_split_empty() -> None:
    assert split_by_token_budget([], 4096) == []


def test_split_single_huge_message() -> None:
    records = [make_record(body="x" * 10000)]
    slices = split_by_token_budget(records, max_context_tokens=256)
    assert len(slices) == 1
    assert len(slices[0]) == 1
