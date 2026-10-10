"""Tests for configuration loading, env overrides, and validation."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from xmpp_chat_summary.config import Config, ConfigError, load_config

EXAMPLE = """
xmpp:
  jid: "alice@example.com/summarizer"
  password: "env:TEST_XMPP_PASSWORD"
  port: 5222
  use_ssl: false
  user_primary_jid: "alice@example.com"
  muc_rooms:
    - jid: "dev@conference.example.com"
      nickname: "summarizer"
  ignore_jids:
    - "bot@example.com"
  ignore_patterns:
    - "^!.*"

llm:
  base_url: "http://localhost:8080/v1"
  api_key: "llama"
  model: "default"

storage:
  database_path: "/tmp/xmpp-test/messages.db"

schedule:
  daily_summary_time: "08:00"
  time_zone: "Europe/Berlin"
"""


def write_config(tmp_path: Path, content: str = EXAMPLE) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(content, encoding="utf-8")
    return path


def test_load_valid_config(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path))
    assert config.xmpp.jid == "alice@example.com/summarizer"
    assert config.xmpp.bare_jid == "alice@example.com"
    assert config.xmpp.resource == "summarizer"
    assert config.xmpp.hostname == "example.com"
    assert config.xmpp.muc_rooms[0].jid == "dev@conference.example.com"
    assert config.llm.base_url == "http://localhost:8080/v1"
    assert config.schedule.daily_summary_time == "08:00"


def test_env_var_reference_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_XMPP_PASSWORD", "s3cret")
    config = load_config(write_config(tmp_path))
    assert config.xmpp.password == "s3cret"


def test_env_var_reference_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_XMPP_PASSWORD", raising=False)
    config = load_config(write_config(tmp_path))
    assert config.xmpp.password == ""


def test_field_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XMPP_SUMMARY_LLM_BASE_URL", "http://override:1234/v1")
    config = load_config(write_config(tmp_path))
    assert config.llm.base_url == "http://override:1234/v1"
    monkeypatch.setenv("XMPP_SUMMARY_XMPP_PORT", "5223")
    config = load_config(write_config(tmp_path))
    assert config.xmpp.port == 5223


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.yaml")


def test_invalid_time_rejected(tmp_path: Path) -> None:
    bad = EXAMPLE.replace('"08:00"', '"25:99"')
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, bad))


def test_expanded_paths(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path))
    assert isinstance(config.storage.expanded_path, Path)
    assert (
        config.schedule.expanded_markdown_dir
        == Path("~/.local/share/xmpp-summary/reports").expanduser()
    )


def test_repo_example_config_is_valid() -> None:
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    if not example.exists():
        pytest.skip("config.example.yaml not found")
    os.environ.setdefault("XMPP_PASSWORD", "dummy")
    config = load_config(example)
    assert isinstance(config, Config)
    assert config.xmpp.jid
