"""Token estimation utilities.

Local models expose no reliable tokenizer over HTTP, so we use a
conservative character-based heuristic (about 4 characters per token for
English text). Callers should reserve headroom for prompt scaffolding.
"""

from __future__ import annotations

CHARS_PER_TOKEN = 4
HEADROOM_TOKENS = 512


def estimate_tokens(text: str) -> int:
    """Estimate the token count of a text using the char/4 heuristic."""
    if not text:
        return 0
    return max(1, len(text) // CHARS_PER_TOKEN)


def estimate_lines_tokens(lines: list[str]) -> int:
    """Estimate tokens for a list of lines (each line is one message)."""
    return sum(estimate_tokens(line) for line in lines)
