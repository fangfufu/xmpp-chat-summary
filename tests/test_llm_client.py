"""Tests for the OpenAI-compatible LLM client (mocked transport)."""

from __future__ import annotations

import json

import httpx
import pytest

from xmpp_chat_summary.config import LlmConfig
from xmpp_chat_summary.llm import LLMClient, LLMUnavailableError


def make_client(handler, **cfg) -> LLMClient:
    config = LlmConfig(base_url="http://mock/v1", **cfg)
    client = LLMClient(config, max_retries=3, base_delay=0.01)
    client._client = httpx.AsyncClient(
        base_url="http://mock/v1",
        headers={"Authorization": "Bearer llama"},
        transport=httpx.MockTransport(handler),
    )
    return client


def completion_handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    assert request.url.path == "/v1/chat/completions"
    assert "Bearer llama" in request.headers["authorization"]
    content = "FINAL ANSWER"
    if body.get("response_format") == {"type": "json_object"}:
        content = json.dumps({"rooms": [{"room_jid": "x", "executive_summary": "ok"}]})
    return httpx.Response(
        200,
        json={"choices": [{"message": {"role": "assistant", "content": content}}]},
    )


@pytest.mark.asyncio
async def test_chat_success() -> None:
    client = make_client(completion_handler)
    result = await client.chat([{"role": "user", "content": "hi"}])
    assert result == "FINAL ANSWER"
    await client.close()


@pytest.mark.asyncio
async def test_chat_json_mode_passes_response_format() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    client = make_client(handler)
    await client.chat([{"role": "user", "content": "hi"}], json_mode=True)
    assert captured["response_format"] == {"type": "json_object"}
    assert captured["model"] == "default"
    await client.close()


@pytest.mark.asyncio
async def test_retry_then_succeed() -> None:
    state = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if state["calls"] < 3:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, json={"choices": [{"message": {"content": "recovered"}}]})

    client = make_client(handler)
    result = await client.chat([{"role": "user", "content": "hi"}])
    assert result == "recovered"
    assert state["calls"] == 3
    await client.close()


@pytest.mark.asyncio
async def test_unavailable_after_retries() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nope")

    client = make_client(handler)
    with pytest.raises(LLMUnavailableError):
        await client.chat([{"role": "user", "content": "hi"}])
    await client.close()


@pytest.mark.asyncio
async def test_empty_completion_raises() -> None:
    from xmpp_chat_summary.llm import LLMResponseError

    client = make_client(
        lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "   "}}]})
    )
    with pytest.raises(LLMResponseError):
        await client.chat([{"role": "user", "content": "hi"}])
    await client.close()


@pytest.mark.asyncio
async def test_check_reports_models_and_latency() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "default"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = make_client(handler)
    result = await client.check()
    assert result["ok"] is True
    assert result["models"] == ["default"]
    assert result["model_available"] is True
    assert result["latency_ms"] >= 0
    await client.close()


@pytest.mark.asyncio
async def test_chat_strips_thinking_tags() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        content = (
            "<think>Step 1: analyzing.\nStep 2: synthesizing.</think>The actual summary output."
        )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": content}}]},
        )

    client = make_client(handler)
    result = await client.chat([{"role": "user", "content": "summarize"}])
    assert result == "The actual summary output."
    await client.close()


@pytest.mark.asyncio
async def test_chat_processes_reasoning_content() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "reasoning_content": "Internal chain-of-thought",
                            "content": "<think>Redundant inline thought</think>Direct answer",
                        }
                    }
                ]
            },
        )

    client = make_client(handler)
    result = await client.chat([{"role": "user", "content": "question"}])
    assert result == "Direct answer"
    await client.close()
