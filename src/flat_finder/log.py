from __future__ import annotations

from typing import Optional

from rich.console import Console

console = Console()


def snippet(text: str, max_len: int = 100) -> str:
    one_line = " ".join(text.split())
    if len(one_line) <= max_len:
        return one_line
    return one_line[: max_len - 3] + "..."


def log_info(message: str) -> None:
    console.print(f"[dim]→[/dim] {message}")


def log_fetch(group: str, post_url: Optional[str], text: str, is_new: bool) -> None:
    status = "new" if is_new else "updated"
    link = post_url or "(no link)"
    console.print(
        f"[cyan]fetch[/cyan] [{status}] [magenta]{group}[/magenta] "
        f"[blue]{link}[/blue]\n  [dim]{snippet(text)}[/dim]"
    )


def log_match(reason: str, text: str) -> None:
    console.print(f"[green]match[/green] {reason}\n  [dim]{snippet(text)}[/dim]")


def log_skip(reason: str, text: str) -> None:
    console.print(f"[yellow]skip[/yellow] {reason}\n  [dim]{snippet(text)}[/dim]")


def log_step(message: str) -> None:
    console.print(f"[bold blue]{message}[/bold blue]")


def log_warn(message: str) -> None:
    console.print(f"[yellow]![/yellow] {message}")
