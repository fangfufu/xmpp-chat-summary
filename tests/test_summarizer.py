"""Tests for the summarization pipeline with a mocked LLM."""

from __future__ import annotations

import json

from conftest import make_record
from xmpp_chat_summary.llm import LLMClient
from xmpp_chat_summary.summarizer import Summarizer


class FakeLLM(LLMClient):
    """LLMClient stub that records calls and returns canned JSON."""

    def __init__(self, config):
        super().__init__(config)
        self.calls: list[list[dict]] = []
        self.failures_left = 0

    async def chat(
        self,
        messages,
        temperature=None,
        max_tokens=None,
        json_mode=False,
        model=None,
    ):
        self.calls.append([dict(m) for m in messages])
        if self.failures_left > 0:
            self.failures_left -= 1
            from xmpp_chat_summary.llm import LLMUnavailableError

            raise LLMUnavailableError("simulated outage")
        user = messages[-1]["content"]
        if "partial digests" in user:
            return json.dumps(
                {"rooms": [{"room_jid": "", "executive_summary": "reduced"}]}
            )
        return json.dumps(
            {
                "rooms": [
                    {
                        "room_jid": "",
                        "executive_summary": "single pass",
                        "action_items": [{"assignee": "Alice", "task": "t"}],
                        "mentions_and_questions": [],
                        "decisions": [],
                        "links": [],
                    }
                ]
            }
        )

    async def close(self):
        pass


async def test_single_pass_summarization(db, sample_config) -> None:
    for i in range(5):
        db.insert_message(make_record(body=f"message {i}", offset_minutes=i))
    fake = FakeLLM(sample_config.llm)
    summarizer = Summarizer(sample_config, db, fake)
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
    report = await summarizer.summarize_range(now, now + timedelta(hours=1))
    assert len(report.rooms) == 1
    room = report.rooms[0]
    assert room.room_jid == "bob@example.com"
    assert room.executive_summary == "single pass"
    assert room.action_items[0].assignee == "Alice"
    assert len(fake.calls) == 1
    user_prompt = fake.calls[0][-1]["content"]
    assert "[2026-10-10 12:00] <bob>: message 0" in user_prompt
    assert "alice" in user_prompt  # user name from primary JID


async def test_map_reduce_when_over_budget(db, sample_config) -> None:
    sample_config.llm.max_context_tokens = 512
    for i in range(60):
        db.insert_message(
            make_record(body="word " * 60, offset_minutes=i,
                        chat_jid="team@conference.example.com", nick="Bob")
        )
    fake = FakeLLM(sample_config.llm)
    summarizer = Summarizer(sample_config, db, fake)
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
    report = await summarizer.summarize_range(now, now + timedelta(hours=2))
    assert len(report.rooms) == 1
    assert report.rooms[0].executive_summary == "reduced"
    # >1 map call + 1 reduce call
    assert len(fake.calls) >= 3
    map_prompts = [
        c[-1]["content"] for c in fake.calls if "slice" in c[-1]["content"]
    ]
    reduce_prompts = [
        c[-1]["content"] for c in fake.calls if "partial digests" in c[-1]["content"]
    ]
    assert len(map_prompts) >= 2
    assert len(reduce_prompts) == 1
    assert report.rooms[0].room_jid == "team@conference.example.com"
    # Room display name comes from the stored chat (first sender nick)
    assert report.rooms[0].room_name == "Bob"


async def test_empty_range(db, sample_config) -> None:
    fake = FakeLLM(sample_config.llm)
    summarizer = Summarizer(sample_config, db, fake)
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    report = await summarizer.summarize_range(now, now + timedelta(hours=1))
    assert report.rooms == []
    assert fake.calls == []


async def test_failed_chat_is_skipped_not_fatal(db, sample_config) -> None:
    from xmpp_chat_summary.llm import LLMUnavailableError

    db.insert_message(make_record(chat_jid="a@example.com", body="x"))
    db.insert_message(make_record(chat_jid="b@example.com", body="y"))

    class FlakyLLM(FakeLLM):
        async def chat(self, messages, *args, **kwargs):
            self.calls.append([dict(m) for m in messages])
            if len(self.calls) == 1:
                raise LLMUnavailableError("down")
            return await super().chat(messages, *args, **kwargs)  # type: ignore[arg-type]

    flaky = FlakyLLM(sample_config.llm)
    summarizer = Summarizer(sample_config, db, flaky)
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
    report = await summarizer.summarize_range(now, now + timedelta(hours=1))
    assert len(report.rooms) == 1
    assert report.rooms[0].room_jid == "b@example.com"
