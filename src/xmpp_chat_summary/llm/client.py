"""OpenAI-compatible LLM connector (llama.cpp server, Ollama, vLLM, OpenAI)."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Sequence

import httpx

from ..config import LlmConfig

log = logging.getLogger(__name__)


class LLMError(Exception):
    """Base class for LLM connector errors."""


class LLMUnavailableError(LLMError):
    """The LLM server could not be reached after all retries."""


class LLMResponseError(LLMError):
    """The LLM server returned an unusable response."""


class LLMClient:
    """Lightweight async client for ``POST /chat/completions``."""

    def __init__(
        self,
        config: LlmConfig,
        max_retries: int = 3,
        base_delay: float = 1.0,
        timeout: httpx.Timeout | None = None,
    ):
        self.config = config
        self.max_retries = max_retries
        self.base_delay = base_delay
        self._client: httpx.AsyncClient | None = None
        self._timeout = timeout or httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.config.base_url.rstrip("/"),
                headers={"Authorization": f"Bearer {self.config.api_key}"},
                timeout=self._timeout,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> LLMClient:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    def _headers_and_path(self) -> tuple[str, dict]:
        return "/chat/completions", {}

    async def chat(
        self,
        messages: Sequence[dict],
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        model: str | None = None,
    ) -> str:
        """Send a chat completion request and return the assistant text."""
        payload: dict = {
            "model": model or self.config.model,
            "messages": list(messages),
            "temperature": self.config.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or self.config.max_output_tokens,
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        last_error: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                response = await self.client.post("/chat/completions", json=payload)
                if response.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(
                        f"LLM server returned {response.status_code}",
                        request=response.request,
                        response=response,
                    )
                response.raise_for_status()
                data = response.json()
                try:
                    choice_msg = data["choices"][0]["message"]
                    content = choice_msg.get("content")
                    reasoning = choice_msg.get("reasoning_content") or choice_msg.get("reasoning")
                    if reasoning:
                        log.debug("LLM reasoning content: %s", reasoning)
                except (KeyError, IndexError, TypeError) as exc:
                    raise LLMResponseError(f"Malformed LLM response: {data!r}") from exc
                if content is None or not str(content).strip():
                    raise LLMResponseError("LLM returned an empty completion")
                content_str = re.sub(r"(?is)<think>.*?</think>", "", str(content))
                content_str = re.sub(r"(?i)</?think>", "", content_str).strip()
                if not content_str:
                    raise LLMResponseError(
                        "LLM returned only reasoning content without final output"
                    )
                return content_str

            except (
                httpx.ConnectError,
                httpx.ConnectTimeout,
                httpx.ReadTimeout,
                httpx.WriteTimeout,
                httpx.PoolTimeout,
                httpx.RemoteProtocolError,
                httpx.HTTPStatusError,
            ) as exc:
                last_error = exc
                if attempt < self.max_retries - 1:
                    delay = self.base_delay * (2**attempt)
                    log.warning(
                        "LLM request failed (%s); retrying in %.1fs (attempt %d/%d)",
                        exc,
                        delay,
                        attempt + 1,
                        self.max_retries,
                    )
                    await asyncio.sleep(delay)
                continue
            except LLMResponseError:
                raise
        raise LLMUnavailableError(
            f"LLM server at {self.config.base_url} unreachable after "
            f"{self.max_retries} attempts: {last_error}"
        ) from last_error

    async def list_models(self) -> list[str]:
        response = await self.client.get("/models")
        response.raise_for_status()
        data = response.json()
        return [m.get("id", "") for m in data.get("data", [])]

    async def check(self) -> dict:
        """Verify connectivity, list models, and measure latency.

        Returns a dict with ``ok``, ``latency_ms``, ``model`` and
        ``models`` keys; raises :class:`LLMUnavailableError` on failure.
        """
        started = time.perf_counter()
        models = await self.list_models()
        available = self.config.model in models
        content = await self.chat(
            [{"role": "user", "content": "Reply with the single word: ok"}],
            max_tokens=8,
            temperature=0.0,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "ok": True,
            "base_url": self.config.base_url,
            "model": self.config.model,
            "model_available": available,
            "models": models,
            "latency_ms": latency_ms,
            "sample_response": content.strip(),
        }
