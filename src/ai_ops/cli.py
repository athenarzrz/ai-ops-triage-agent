import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer
import uvicorn
from rich.console import Console
from rich.table import Table

from ai_ops.config import get_settings
from ai_ops.models import IngestInput, WorkItem
from ai_ops.parsers import parse_path
from ai_ops.pipeline import (
    approve_and_dispatch,
    load_realistic_ops_batch,
    process_ingest,
)
from ai_ops.storage import OpsStorage

app = typer.Typer(help="Autonomous AI Operations & Document Triage CLI")
console = Console()


def _print_items(items: list[WorkItem], db_path: Path) -> None:
    table = Table(title=f"AI Ops Triage Queue ({len(items)} items)")
    table.add_column("ID", justify="right", style="bold")
    table.add_column("Priority")
    table.add_column("Category / Queue")
    table.add_column("Status")
    table.add_column("Subject / Sender")
    table.add_column("Amounts & Risks")

    for it in items:
        amt = ", ".join(it.entities.amounts)
        risks = ", ".join(it.entities.risk_flags)
        meta = " | ".join(x for x in (amt, risks) if x) or "-"
        table.add_row(
            str(it.id),
            f"{it.priority} ({it.sla_minutes}m)",
            f"{it.category}\n[dim]-> {it.target_queue}[/dim]",
            it.status,
            f"{it.subject[:48]}\n[dim]{it.sender}[/dim]",
            meta,
        )

    console.print(table)
    console.print(f"[green]Stored in[/green] {db_path}")


@app.command()
def process(
    path: Annotated[Path, typer.Argument(help="File or directory (.pdf, .eml, .txt, .json).")],
) -> None:
    """Parse and triage a file or directory of operational documents."""
    if not path.exists():
        console.print(f"[red]Path not found:[/red] {path}")
        raise typer.Exit(code=1)

    settings = get_settings()
    inputs = parse_path(path)
    if not inputs:
        console.print("[yellow]No supported files (.pdf, .eml, .txt, .md, .json) found.[/yellow]")
        raise typer.Exit(code=1)

    async def _run() -> list[WorkItem]:
        return [await process_ingest(inp, settings=settings) for inp in inputs]

    items = asyncio.run(_run())
    _print_items(items, settings.ops_db_path)


@app.command()
def ingest(
    text: Annotated[str, typer.Option("--text", "-t", help="Message or ticket body.")],
    sender: Annotated[str, typer.Option("--sender", "-s", help="Sender email/name.")] = "cli@user.local",
    subject: Annotated[str, typer.Option("--subject", help="Subject line.")] = "Incoming Ops Request",
) -> None:
    """Triage a single text message from CLI."""
    settings = get_settings()
    item = asyncio.run(
        process_ingest(
            IngestInput(source_type="cli", sender=sender, subject=subject, content=text),
            settings=settings,
        )
    )
    _print_items([item], settings.ops_db_path)


@app.command()
def demo() -> None:
    """Run the built-in 6-case operational triage batch."""
    settings = get_settings()
    items = asyncio.run(load_realistic_ops_batch(settings=settings))
    _print_items(items, settings.ops_db_path)


@app.command(name="list")
def list_cmd(
    status: Annotated[str, typer.Option("--status", help="Filter by status.")] = "",
    priority: Annotated[str, typer.Option("--priority", help="Filter by priority.")] = "",
) -> None:
    """List triaged work items from SQLite."""
    settings = get_settings()
    items = OpsStorage(settings.ops_db_path).list_items(status=status, priority=priority)
    _print_items(items, settings.ops_db_path)


@app.command()
def approve(
    item_id: Annotated[int, typer.Argument(help="Work item ID to approve and dispatch.")],
) -> None:
    """Approve a needs_review item and dispatch it."""
    settings = get_settings()
    updated = asyncio.run(approve_and_dispatch(item_id, settings=settings))
    if updated is None:
        console.print(f"[red]Work item #{item_id} not found.[/red]")
        raise typer.Exit(code=1)
    console.print(f"[green]Item #{item_id} -> {updated.status}[/green] (queue: {updated.target_queue})")


@app.command()
def web(
    host: Annotated[str, typer.Option("--host", help="Bind host.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Bind port.")] = 8010,
) -> None:
    """Start the FastAPI AI Operations Console."""
    uvicorn.run("ai_ops.web:app", host=host, port=port, reload=False)


@app.command()
def export(
    fmt: Annotated[str, typer.Option("--format", "-f", help="Export format: csv or json.")] = "csv",
    output: Annotated[
        Path, typer.Option("--output", "-o", help="Output file path.")
    ] = Path("exports/ops_report.csv"),
) -> None:
    """Export work items to CSV or JSON."""
    settings = get_settings()
    storage = OpsStorage(settings.ops_db_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if fmt.lower() == "csv":
        output.write_text(storage.export_csv(), encoding="utf-8")
    elif fmt.lower() == "json":
        items = storage.list_items()
        output.write_text(
            json.dumps([it.model_dump(mode="json") for it in items], indent=2),
            encoding="utf-8",
        )
    else:
        console.print(f"[red]Unsupported format:[/red] {fmt}")
        raise typer.Exit(code=1)
    console.print(f"[green]Exported to[/green] {output}")


if __name__ == "__main__":
    app()
