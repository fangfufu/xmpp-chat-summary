"""Rich terminal rendering of summary reports."""

from __future__ import annotations

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..models import Report


def render_report(report: Report, console: Console) -> None:
    period = report.summary_period
    header = f"Chat digest  ({period.start or '?'} -> {period.end or '?'})"
    console.print(Panel(header, style="bold cyan"))

    if not report.rooms:
        console.print("[dim]No notable activity in this time range.[/dim]")
        return

    total_actions = len(report.all_action_items())
    total_mentions = len(report.all_mentions())
    console.print(
        f"Rooms: [bold]{len(report.rooms)}[/bold]   "
        f"Action items: [bold yellow]{total_actions}[/bold yellow]   "
        f"Mentions: [bold red]{total_mentions}[/bold red]\n"
    )

    for room in report.rooms:
        _render_room(room, console)


def _render_room(room, console: Console) -> None:
    title = room.room_name or room.room_jid
    subtitle = f"[dim]{room.room_jid}[/dim]"
    console.print(f"\n[bold magenta]## {title}[/bold magenta]  {subtitle}")
    if room.executive_summary:
        console.print(Markdown(room.executive_summary))

    if room.action_items:
        table = Table(title="Action items", title_justify="left", show_lines=False)
        table.add_column("", width=3)
        table.add_column("Assignee", style="cyan", no_wrap=True)
        table.add_column("Task")
        for item in room.action_items:
            table.add_row("[yellow][ ][/yellow]", item.assignee or "-", item.task)
        console.print(table)

    if room.mentions_and_questions:
        text = Text()
        text.append("Mentions / questions:\n", style="bold red")
        for mention in room.mentions_and_questions:
            text.append(f"  * {mention}\n")
        console.print(text)

    if room.decisions:
        console.print("[bold green]Decisions:[/bold green]")
        for decision in room.decisions:
            console.print(f"  [green]-[/green] {decision}")

    if room.links:
        console.print("[bold]Links:[/bold]")
        for link in room.links:
            console.print(f"  [blue underline]{link}[/blue underline]")
