"""Tests for the autoconfiguration wizard."""

from __future__ import annotations

import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import yaml
from typer.testing import CliRunner

from xmpp_chat_summary.cli import app
from xmpp_chat_summary.config import Config, LlmConfig
from xmpp_chat_summary.wizard import (
    check_llm_server,
    detect_system_timezone,
    find_xmpp_summary_bin,
    format_config_yaml,
    generate_systemd_service,
    install_systemd_service,
    is_valid_time_format,
    is_valid_timezone,
    run_wizard,
    write_config_file,
)

runner = CliRunner()


def test_timezone_validation() -> None:
    assert is_valid_timezone("UTC")
    assert is_valid_timezone("Europe/London")
    assert is_valid_timezone("America/New_York")
    assert not is_valid_timezone("Mars/Olympus_Mons")
    assert not is_valid_timezone("")


def test_time_format_validation() -> None:
    assert is_valid_time_format("00:00")
    assert is_valid_time_format("08:00")
    assert is_valid_time_format("23:59")
    assert not is_valid_time_format("24:00")
    assert not is_valid_time_format("08:60")
    assert not is_valid_time_format("8:00")
    assert not is_valid_time_format("invalid")
    assert not is_valid_time_format("12:00:00")


def test_detect_system_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Europe/Paris")
    assert detect_system_timezone() == "Europe/Paris"

    monkeypatch.setenv("TZ", "Invalid/Timezone")
    detected = detect_system_timezone()
    assert is_valid_timezone(detected)


def test_find_xmpp_summary_bin() -> None:
    bin_path = find_xmpp_summary_bin()
    assert isinstance(bin_path, str)
    assert len(bin_path) > 0


def test_format_config_yaml_and_validation() -> None:
    data = {
        "xmpp": {
            "jid": "alice@example.com/summarizer",
            "password": "env:XMPP_PASSWORD",
            "server": "xmpp.example.com",
            "port": 5222,
            "use_ssl": False,
            "user_primary_jid": "alice@example.com",
            "muc_rooms": [
                {"jid": "general@conference.example.com", "nickname": "summarizer"},
            ],
            "ignore_jids": ["bot@example.com"],
            "ignore_patterns": ["^!.*", "^\\[bot\\].*"],
        },
        "llm": {
            "backend": "openai",
            "base_url": "http://localhost:8080/v1",
            "api_key": "llama",
            "model": "default",
            "max_context_tokens": 8192,
            "max_output_tokens": 1024,
            "temperature": 0.2,
        },
        "storage": {
            "database_path": "~/.local/share/xmpp-summary/messages.db",
        },
        "schedule": {
            "daily_summary_time": "08:00",
            "time_zone": "Europe/London",
            "deliver_via_xmpp": True,
            "save_to_markdown": True,
            "markdown_dir": "~/.local/share/xmpp-summary/reports",
            "sync_interval_minutes": 60,
            "max_messages_per_run": 5000,
        },
    }

    yaml_text = format_config_yaml(data)
    assert "xmpp:" in yaml_text
    assert 'jid: "alice@example.com/summarizer"' in yaml_text
    assert 'server: "xmpp.example.com"' in yaml_text
    assert "ignore_patterns:" in yaml_text

    # Parse and validate with Pydantic
    parsed = yaml.safe_load(yaml_text)
    config = Config.model_validate(parsed)
    assert config.xmpp.jid == "alice@example.com/summarizer"
    assert config.xmpp.server == "xmpp.example.com"
    assert len(config.xmpp.muc_rooms) == 1
    assert config.xmpp.muc_rooms[0].jid == "general@conference.example.com"
    assert config.schedule.time_zone == "Europe/London"
    assert config.xmpp.ignore_patterns == ["^!.*", "^\\[bot\\].*"]


def test_write_config_file(tmp_path: Path) -> None:
    cfg_file = tmp_path / "subdir" / "config.yaml"
    content = "xmpp:\n  jid: test@example.com/summarizer\n"
    write_config_file(cfg_file, content)

    assert cfg_file.exists()
    assert cfg_file.read_text(encoding="utf-8") == content
    mode = stat.S_IMODE(cfg_file.stat().st_mode)
    assert mode == 0o600


def test_generate_systemd_service(tmp_path: Path) -> None:
    cfg_file = Path.home() / ".config" / "xmpp-summary" / "config.yaml"
    content = generate_systemd_service(
        exec_path="/usr/bin/xmpp-summary",
        config_path=cfg_file,
        env_vars={"XMPP_PASSWORD": "secret_password"},
    )

    assert "[Unit]" in content
    assert "Description=Privacy-First XMPP Chat Monitor and LLM Summarizer" in content
    assert "Environment=XMPP_PASSWORD=secret_password" in content
    assert (
        "ExecStart=/usr/bin/xmpp-summary daemon --config %h/.config/xmpp-summary/config.yaml"
        in content
    )
    assert "Restart=on-failure" in content
    assert "[Install]" in content


def test_install_systemd_service(tmp_path: Path) -> None:
    service_file = tmp_path / "systemd" / "xmpp-summary.service"
    service_content = "[Unit]\nDescription=Test\n"
    installed = install_systemd_service(
        service_content, service_path=service_file, enable_and_start=False
    )

    assert installed == service_file
    assert service_file.exists()
    assert service_file.read_text(encoding="utf-8") == service_content
    mode = stat.S_IMODE(service_file.stat().st_mode)
    assert mode == 0o600


@pytest.mark.asyncio
async def test_check_llm_server_mock() -> None:
    llm_cfg = LlmConfig(base_url="http://localhost:8080/v1")
    with patch("xmpp_chat_summary.wizard.LLMClient") as mock_client_cls:
        mock_instance = AsyncMock()
        mock_instance.check.return_value = {
            "ok": True,
            "base_url": "http://localhost:8080/v1",
            "model": "default",
            "model_available": True,
            "models": ["default"],
            "latency_ms": 42,
            "sample_response": "ok",
        }
        mock_client_cls.return_value = mock_instance
        from rich.console import Console

        console = Console(record=True)
        success = await check_llm_server(llm_cfg, console)
        assert success is True


def test_run_wizard_non_interactive(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    ret = run_wizard(
        config_path=cfg_file,
        interactive=False,
        force=True,
        test_llm_on_finish=False,
        setup_systemd=False,
        jid="bob@chat.org/summarizer",
        password="secretpassword",
        llm_backend="ollama",
        daily_summary_time="09:15",
        time_zone="UTC",
    )
    assert ret == 0
    assert cfg_file.exists()
    parsed = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert parsed["xmpp"]["jid"] == "bob@chat.org/summarizer"
    assert parsed["xmpp"]["password"] == "secretpassword"
    assert parsed["llm"]["base_url"] == "http://localhost:11434/v1"
    assert parsed["schedule"]["daily_summary_time"] == "09:15"


def test_run_wizard_refuses_overwrite_without_force(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("existing: true\n")

    ret = run_wizard(
        config_path=cfg_file,
        interactive=False,
        force=False,
    )
    assert ret == 1


def test_run_wizard_interactive_simulation(tmp_path: Path) -> None:
    cfg_file = tmp_path / "interactive_config.yaml"

    with (
        patch("xmpp_chat_summary.wizard.Prompt.ask") as mock_prompt,
        patch("xmpp_chat_summary.wizard.Confirm.ask") as mock_confirm,
        patch("xmpp_chat_summary.wizard.IntPrompt.ask") as mock_int_prompt,
    ):
        # Setup answers
        mock_prompt.side_effect = [
            "carol@example.com/summarizer",  # JID
            "XMPP_PASSWORD",  # Env var
            "",  # Server
            "1",  # Connection security (STARTTLS)
            "carol@example.com",  # Primary JID
            "",  # Ignore JIDs
            "1",  # LLM choice (llama.cpp)
            str(tmp_path / "messages.db"),  # Storage DB
            "07:30",  # Daily summary time
            "UTC",  # Timezone
            str(tmp_path / "reports"),  # Markdown dir
        ]
        mock_confirm.side_effect = [
            True,  # Use env password
            False,  # MUC rooms
            True,  # Default noise filters
            False,  # Customize LLM tokens
            True,  # Deliver via XMPP
            True,  # Save to markdown
            False,  # Test LLM now
            False,  # Systemd service
        ]
        mock_int_prompt.side_effect = [
            60,  # Sync interval
        ]

        ret = run_wizard(
            config_path=cfg_file,
            interactive=True,
            force=True,
        )
        assert ret == 0
        assert cfg_file.exists()
        parsed = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
        assert parsed["xmpp"]["jid"] == "carol@example.com/summarizer"
        assert parsed["schedule"]["daily_summary_time"] == "07:30"


def test_cli_init_command_help() -> None:
    result = runner.invoke(app, ["init", "--help"])
    assert result.exit_code == 0
    assert "Run interactive setup wizard" in result.output


def test_cli_config_init_command_help() -> None:
    result = runner.invoke(app, ["config", "init", "--help"])
    assert result.exit_code == 0
    assert "Run interactive setup wizard" in result.output


def test_cli_init_non_interactive(tmp_path: Path) -> None:
    cfg_file = tmp_path / "cli_init.yaml"
    result = runner.invoke(
        app,
        [
            "init",
            "--config",
            str(cfg_file),
            "--non-interactive",
            "--force",
            "--no-test-llm",
            "--no-systemd",
        ],
    )
    assert result.exit_code == 0
    assert cfg_file.exists()


def test_standalone_script_execution(tmp_path: Path) -> None:
    cfg_file = tmp_path / "script_config.yaml"
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "autoconfig.py"

    proc = subprocess.run(
        [
            sys.executable,
            str(script_path),
            "--config",
            str(cfg_file),
            "--non-interactive",
            "--force",
            "--no-test-llm",
            "--no-systemd",
            "--jid",
            "dave@example.org/summarizer",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert cfg_file.exists()
    parsed = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert parsed["xmpp"]["jid"] == "dave@example.org/summarizer"
