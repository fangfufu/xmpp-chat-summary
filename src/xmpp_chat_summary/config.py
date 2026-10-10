"""Configuration loading, validation, and environment variable overrides."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "xmpp-summary" / "config.yaml"

ENV_PREFIX = "XMPP_SUMMARY_"
ENV_VAR_REF_PREFIX = "env:"


class MucRoomConfig(BaseModel):
    jid: str
    nickname: str = "summarizer"


class XmppConfig(BaseModel):
    jid: str
    password: str = ""
    server: str | None = None
    port: int = 5222
    use_ssl: bool = False
    user_primary_jid: str | None = None
    muc_rooms: list[MucRoomConfig] = Field(default_factory=list)
    ignore_jids: list[str] = Field(default_factory=list)
    ignore_patterns: list[str] = Field(default_factory=list)

    @property
    def bare_jid(self) -> str:
        return self.jid.split("/")[0]

    @property
    def resource(self) -> str:
        if "/" in self.jid:
            return self.jid.split("/", 1)[1]
        return "summarizer"

    @property
    def domain(self) -> str:
        return self.bare_jid.split("@")[1] if "@" in self.bare_jid else ""

    @property
    def hostname(self) -> str:
        return self.server or self.domain


class LlmConfig(BaseModel):
    backend: str = "openai"
    base_url: str = "http://localhost:8080/v1"
    api_key: str = "llama"
    model: str = "default"
    max_context_tokens: int = 8192
    max_output_tokens: int = 1024
    temperature: float = 0.2

    @field_validator("max_context_tokens")
    @classmethod
    def _context_positive(cls, v: int) -> int:
        if v < 256:
            raise ValueError("max_context_tokens must be >= 256")
        return v

    @field_validator("max_output_tokens")
    @classmethod
    def _output_positive(cls, v: int) -> int:
        if v < 16:
            raise ValueError("max_output_tokens must be >= 16")
        return v


class StorageConfig(BaseModel):
    database_path: str = "~/.local/share/xmpp-summary/messages.db"

    @property
    def expanded_path(self) -> Path:
        return Path(self.database_path).expanduser()


class ScheduleConfig(BaseModel):
    daily_summary_time: str = "08:00"
    time_zone: str = "UTC"
    deliver_via_xmpp: bool = True
    save_to_markdown: bool = True
    markdown_dir: str = "~/.local/share/xmpp-summary/reports"
    sync_interval_minutes: int = 60
    max_messages_per_run: int = 5000

    @field_validator("daily_summary_time")
    @classmethod
    def _valid_time(cls, v: str) -> str:
        parts = v.split(":")
        if len(parts) != 2:
            raise ValueError("daily_summary_time must be HH:MM")
        hh, mm = int(parts[0]), int(parts[1])
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError("daily_summary_time must be HH:MM with valid hour/minute")
        return v

    @property
    def expanded_markdown_dir(self) -> Path:
        return Path(self.markdown_dir).expanduser()


class Config(BaseModel):
    xmpp: XmppConfig
    llm: LlmConfig = Field(default_factory=LlmConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)

    def resolve_secrets(self) -> Config:
        """Replace `env:VAR` references with actual environment values.

        Recursively walks all string fields. Also supports whole-field
        environment overrides of the form `XMPP_SUMMARY_<SECTION>_<FIELD>`
        (upper-cased, e.g. `XMPP_SUMMARY_XMPP_PASSWORD`).
        """
        data = self.model_dump()
        _apply_env_overrides(data)
        data = _resolve_env_refs(data)
        return Config.model_validate(data)


def _apply_env_overrides(data: dict) -> None:
    for section, section_data in data.items():
        if not isinstance(section_data, dict):
            continue
        for field in list(section_data):
            env_name = f"{ENV_PREFIX}{section}_{field}".upper()
            value = os.environ.get(env_name)
            if value is None:
                continue
            current = section_data[field]
            if isinstance(current, bool):
                section_data[field] = value.lower() in ("1", "true", "yes", "on")
            elif isinstance(current, int):
                section_data[field] = int(value)
            elif isinstance(current, float):
                section_data[field] = float(value)
            else:
                section_data[field] = value


def _resolve_env_refs(value):
    if isinstance(value, str) and value.startswith(ENV_VAR_REF_PREFIX):
        var = value[len(ENV_VAR_REF_PREFIX) :]
        return os.environ.get(var, "")
    if isinstance(value, dict):
        return {k: _resolve_env_refs(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env_refs(v) for v in value]
    return value


class ConfigError(Exception):
    pass


def find_config(explicit: Path | None = None) -> Path | None:
    if explicit is not None:
        if not explicit.exists():
            raise ConfigError(f"Config file not found: {explicit}")
        return explicit
    if DEFAULT_CONFIG_PATH.exists():
        return DEFAULT_CONFIG_PATH
    return None


def load_config(explicit: Path | None = None) -> Config:
    path = find_config(explicit)
    if path is None:
        raise ConfigError(
            f"No configuration file found. Looked at {DEFAULT_CONFIG_PATH}. "
            "Copy config.example.yaml to ~/.config/xmpp-summary/config.yaml "
            "or pass --config."
        )
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    try:
        config = Config.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"Invalid configuration: {exc}") from exc
    return config.resolve_secrets()


def config_path_for_help(explicit: Path | None) -> str:
    if explicit:
        return str(explicit)
    return str(DEFAULT_CONFIG_PATH)
