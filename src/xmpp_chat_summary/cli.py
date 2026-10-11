"""Typer CLI for xmpp-chat-summary."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from . import __version__
from .config import Config, ConfigError, config_path_for_help, load_config
from .database import Database
from .delivery import render_report
from .delivery.markdown import report_to_json, report_to_markdown, save_markdown
from .delivery.xmpp_send import send_xmpp_digest
from .llm import LLMClient
from .summarizer import Summarizer
from .times import parse_time_range

app = typer.Typer(
    name="xmpp-summary",
    help="Privacy-first XMPP chat monitor and LLM summarizer.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err_console = Console(stderr=True)

ConfigOption = typer.Option(
    None,
    "--config",
    "-c",
    help="Path to config.yaml",
    exists=True,
    dir_okay=False,
    readable=True,
)

InitConfigOption = typer.Option(
    None,
    "--config",
    "-c",
    help="Target path for config.yaml",
    dir_okay=False,
)


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=err_console, rich_tracebacks=True, show_path=False)],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("slixmpp").setLevel(logging.DEBUG if verbose else logging.WARNING)


def _load(config_path: Path | None) -> Config:
    try:
        return load_config(config_path)
    except ConfigError as exc:
        err_console.print(f"[red]Configuration error:[/red] {exc}")
        raise typer.Exit(code=1) from None


def _open_db(config: Config) -> Database:
    return Database(config.storage.expanded_path)


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"xmpp-chat-summary {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        help="Show version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Debug logging."),
) -> None:
    _setup_logging(verbose)


# ----------------------------------------------------------------------
# config
# ----------------------------------------------------------------------

config_app = typer.Typer(help="Inspect and validate configuration.", no_args_is_help=True)
app.add_typer(config_app, name="config")


@config_app.command("validate")
def config_validate(
    config_path: Path | None = ConfigOption,
) -> None:
    """Validate config.yaml and print the resolved sections."""
    config = _load(config_path)
    path = config_path_for_help(config_path)
    console.print(f"[green]Configuration valid:[/green] {path}")
    table = Table(title="Resolved configuration", show_header=False)
    table.add_column("key")
    table.add_column("value")
    masked = config.model_dump()
    masked["xmpp"]["password"] = "***"
    for section, data in masked.items():
        for key, value in data.items():
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value) or "-"
            table.add_row(f"{section}.{key}", str(value))
    console.print(table)


@config_app.command("init")
def config_init(
    config_path: Path | None = InitConfigOption,
    non_interactive: bool = typer.Option(
        False, "--non-interactive", help="Run non-interactively using defaults."
    ),
    force: bool = typer.Option(
        False, "--force", "-f", help="Overwrite existing configuration without prompting."
    ),
    test_llm: bool = typer.Option(
        True, "--test-llm/--no-test-llm", help="Test LLM server connectivity after setup."
    ),
    systemd: bool | None = typer.Option(
        None, "--systemd/--no-systemd", help="Configure systemd user service."
    ),
) -> None:
    """Run interactive setup wizard based on docs/CONFIGURATION.md."""
    from .wizard import run_wizard

    code = run_wizard(
        config_path=config_path,
        interactive=not non_interactive,
        force=force,
        test_llm_on_finish=test_llm,
        setup_systemd=systemd,
    )
    raise typer.Exit(code=code)


@app.command("init")
def init(
    config_path: Path | None = InitConfigOption,
    non_interactive: bool = typer.Option(
        False, "--non-interactive", help="Run non-interactively using defaults."
    ),
    force: bool = typer.Option(
        False, "--force", "-f", help="Overwrite existing configuration without prompting."
    ),
    test_llm: bool = typer.Option(
        True, "--test-llm/--no-test-llm", help="Test LLM server connectivity after setup."
    ),
    systemd: bool | None = typer.Option(
        None, "--systemd/--no-systemd", help="Configure systemd user service."
    ),
) -> None:
    """Run interactive setup wizard based on docs/CONFIGURATION.md."""
    from .wizard import run_wizard

    code = run_wizard(
        config_path=config_path,
        interactive=not non_interactive,
        force=force,
        test_llm_on_finish=test_llm,
        setup_systemd=systemd,
    )
    raise typer.Exit(code=code)


# ----------------------------------------------------------------------
# sync
# ----------------------------------------------------------------------


@app.command()
def sync(
    config_path: Path | None = ConfigOption,
    since: str | None = typer.Option(
        None, help="Start time (ISO or '24 hours ago', default: last stored)."
    ),
    until: str | None = typer.Option(None, help="End time (default: now)."),
    room: str | None = typer.Option(None, help="Only sync this room JID or contact JID."),
) -> None:
    """Fetch historical messages from the server's MAM archive."""
    config = _load(config_path)
    db = _open_db(config)

    async def run() -> int:
        from .xmpp_ingestor import XmppIngestor

        now = datetime.now(timezone.utc)
        if since or until:
            since_dt, until_dt = parse_time_range(since, until)
        else:
            last = db.last_timestamp()
            since_dt = last or (now - timedelta(hours=24))
            until_dt = now
        ingestor = XmppIngestor(config, db)
        await ingestor.start()
        try:
            if room:
                inserted, dup = await ingestor.sync_mam(since_dt, until_dt, room_jid=room)
            else:
                inserted, dup = await ingestor.sync_all(since_dt, until_dt)
            stats = db.stats()
            table = Table(title="MAM sync complete")
            table.add_column("Metric")
            table.add_column("Value")
            table.add_row("New messages", str(inserted))
            table.add_row("Duplicates skipped", str(dup))
            table.add_row("Total stored", str(stats["messages"]))
            table.add_row("Flood-filtered", str(ingestor.flood_dropped))
            console.print(table)
        finally:
            await ingestor.stop()
        return 0

    try:
        raise typer.Exit(asyncio.run(run()))
    except ConfigError:
        raise typer.Exit(code=1) from None


# ----------------------------------------------------------------------
# summarize
# ----------------------------------------------------------------------


@app.command()
def summarize(
    config_path: Path | None = ConfigOption,
    since: str | None = typer.Option(None, help="Start time (default: 24 hours ago)."),
    until: str | None = typer.Option(None, help="End time (default: now)."),
    fmt: str = typer.Option("terminal", "--format", help="terminal | markdown | json"),
    output_dir: Path | None = typer.Option(None, help="Directory for Markdown/JSON output."),
    send_xmpp: bool = typer.Option(False, help="Also deliver the digest over XMPP."),
) -> None:
    """Summarize stored messages via the local LLM."""
    config = _load(config_path)
    db = _open_db(config)
    try:
        since_dt, until_dt = parse_time_range(since, until)
    except ValueError as exc:
        err_console.print(f"[red]Invalid time range:[/red] {exc}")
        raise typer.Exit(code=2) from None

    async def run() -> int:
        async with LLMClient(config.llm) as llm:
            summarizer = Summarizer(config, db, llm)
            with console.status("[bold cyan]Generating summary..."):
                report = await summarizer.summarize_range(since_dt, until_dt)
        if fmt == "json":
            if output_dir:
                out = output_dir.expanduser() / datetime.now(timezone.utc).strftime("%Y-%m-%d.json")
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(report_to_json(report), encoding="utf-8")
                console.print(f"[green]Wrote[/green] {out}")
            else:
                typer.echo(report_to_json(report))
        elif fmt == "markdown":
            directory = (output_dir or config.schedule.expanded_markdown_dir).expanduser()
            path = save_markdown(report, directory)
            console.print(f"[green]Wrote[/green] {path}")
        else:
            render_report(report, console)
        if send_xmpp:
            console.print("[dim]Sending digest over XMPP...[/dim]")
            await send_xmpp_digest(config, report_to_markdown(report))
        return 0

    try:
        code = asyncio.run(run())
    except Exception as exc:
        err_console.print(f"[red]Summary failed:[/red] {exc}")
        code = 1
    finally:
        db.close()
    raise typer.Exit(code=code)


# ----------------------------------------------------------------------
# daemon
# ----------------------------------------------------------------------


@app.command()
def daemon(
    config_path: Path | None = ConfigOption,
) -> None:
    """Run continuously: live capture, scheduled summaries, MAM verification."""
    config = _load(config_path)
    db = _open_db(config)

    async def run() -> int:
        from .daemon import Daemon

        await Daemon(config, db).run()
        return 0

    try:
        raise typer.Exit(asyncio.run(run()))
    finally:
        db.close()


# ----------------------------------------------------------------------
# test-llm
# ----------------------------------------------------------------------


@app.command("test-llm")
def test_llm(
    config_path: Path | None = ConfigOption,
) -> None:
    """Verify connectivity to the LLM server and measure latency."""
    config = _load(config_path)
    llm = LLMClient(config.llm)

    async def run() -> int:
        async with llm:
            with console.status("[bold cyan]Contacting LLM server..."):
                result = await llm.check()
        table = Table(title="LLM server check", show_header=False)
        table.add_column("Field")
        table.add_column("Value")
        table.add_row("Base URL", result["base_url"])
        table.add_row("Configured model", result["model"])
        table.add_row(
            "Model available",
            "[green]yes[/green]" if result["model_available"] else "[yellow]no[/yellow]",
        )
        table.add_row("Available models", ", ".join(result["models"]) or "-")
        table.add_row("Latency", f"{result['latency_ms']} ms")
        table.add_row("Sample response", result["sample_response"])
        console.print(table)
        return 0

    try:
        code = asyncio.run(run())
    except Exception as exc:
        err_console.print(f"[red]LLM check failed:[/red] {exc}")
        code = 1
    raise typer.Exit(code=code)


# ----------------------------------------------------------------------
# search
# ----------------------------------------------------------------------


@app.command()
def search(
    query: str = typer.Argument(..., help="Full-text query (SQLite FTS5)."),
    config_path: Path | None = ConfigOption,
    limit: int = typer.Option(50, help="Maximum number of results."),
) -> None:
    """Search stored messages using SQLite FTS5."""
    config = _load(config_path)
    db = _open_db(config)
    try:
        results = db.search(query, limit=limit)
        if not results:
            console.print("[dim]No matches.[/dim]")
            return
        table = Table(title=f"Search results for {query!r}")
        table.add_column("Time", style="dim", no_wrap=True)
        table.add_column("Chat")
        table.add_column("From")
        table.add_column("Message", max_width=60, overflow="ellipsis")
        for rec in results:
            table.add_row(
                rec.timestamp.strftime("%Y-%m-%d %H:%M"),
                rec.chat_jid,
                rec.sender_nick or rec.sender_jid.split("@")[0],
                rec.body,
            )
        console.print(table)
    finally:
        db.close()


# ----------------------------------------------------------------------
# status
# ----------------------------------------------------------------------


@app.command()
def status(
    config_path: Path | None = ConfigOption,
) -> None:
    """Show warehouse statistics and configuration summary."""
    config = _load(config_path)
    db = _open_db(config)
    try:
        stats = db.stats()
        table = Table(title="Warehouse status", show_header=False)
        table.add_column("Field")
        table.add_column("Value")
        for key in (
            "database_path",
            "messages",
            "processed",
            "chats",
            "first_message",
            "last_message",
        ):
            table.add_row(key, str(stats[key] or "-"))
        console.print(table)
        chats = db.list_chats()
        if chats:
            chat_table = Table(title="Chats")
            chat_table.add_column("JID")
            chat_table.add_column("Name")
            chat_table.add_column("Type")
            chat_table.add_column("Messages", justify="right")
            chat_table.add_column("Last message", style="dim")
            for chat in chats[:20]:
                chat_table.add_row(
                    chat["jid"],
                    chat["name"] or "-",
                    chat["chat_type"],
                    str(chat["message_count"] or 0),
                    chat["last_message"] or "-",
                )
            console.print(chat_table)
    finally:
        db.close()


if __name__ == "__main__":
    app()
