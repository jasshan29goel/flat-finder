from __future__ import annotations

from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.table import Table

from flat_finder.config import (
    BROWSER_DATA_DIR,
    DEFAULT_CONFIG_PATH,
    DEFAULT_DB_PATH,
    load_config,
)
from flat_finder.db import Database
from flat_finder.filter import evaluate_posts
from flat_finder.log import log_match, log_skip, log_step
from flat_finder.scraper import (
    LoginRequiredError,
    group_display_name,
    run_login_flow,
    scrape_groups,
)

app = typer.Typer(
    name="flat-finder",
    help="Scrape Facebook groups and find flatmate posts matching your criteria.",
    no_args_is_help=True,
)
console = Console()


@app.command()
def login(
    browser_data: Annotated[
        Path,
        typer.Option("--browser-data", help="Directory for persistent browser session"),
    ] = BROWSER_DATA_DIR,
) -> None:
    """Open Facebook in a browser and save your login session."""
    try:
        run_login_flow(browser_data)
    except LoginRequiredError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1) from e


@app.command()
def scrape(
    config: Annotated[
        Path,
        typer.Option("--config", "-c", help="Path to config.yaml"),
    ] = DEFAULT_CONFIG_PATH,
    groups: Annotated[
        Optional[list[str]],
        typer.Option("--groups", "-g", help="Group URLs (overrides config)"),
    ] = None,
    scrolls: Annotated[
        Optional[int],
        typer.Option("--scrolls", help="Scroll cycles per group"),
    ] = None,
    delay: Annotated[
        Optional[float],
        typer.Option("--delay", help="Seconds between scrolls"),
    ] = None,
    db_path: Annotated[
        Path,
        typer.Option("--db", help="SQLite database path"),
    ] = DEFAULT_DB_PATH,
    browser_data: Annotated[
        Path,
        typer.Option("--browser-data", help="Browser session directory"),
    ] = BROWSER_DATA_DIR,
    headless: Annotated[
        bool,
        typer.Option(
            "--headless/--no-headless",
            help="Run browser headless (Facebook often blocks headless; default is visible)",
        ),
    ] = False,
    days: Annotated[
        int,
        typer.Option("--days", help="Scrape posts from the last N days (chronological feed)"),
    ] = 1,
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help="Log each post as it is fetched",
        is_flag=True,
    ),
) -> None:
    """Scrape posts from configured Facebook groups."""
    try:
        cfg = load_config(config)
    except FileNotFoundError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1) from e

    group_urls = groups if groups else cfg.groups
    if not group_urls:
        console.print("[red]Error:[/red] No groups configured. Add URLs to config.yaml or use --groups.")
        raise typer.Exit(1)

    scrape_cfg = cfg.scrape
    if scrolls is not None:
        scrape_cfg.scrolls = scrolls
    if delay is not None:
        scrape_cfg.delay_seconds = delay

    database = Database(db_path)
    try:
        console.print(f"Scraping {len(group_urls)} group(s)...")
        result = scrape_groups(
            group_urls=group_urls,
            scrape_config=scrape_cfg,
            db=database,
            browser_data_dir=browser_data,
            headless=headless,
            verbose=verbose,
            max_days=days,
        )
        console.print(
            f"[green]Done.[/green] Extracted {result.total_extracted} posts — "
            f"{result.new_count} new, {result.updated_count} updated. "
            f"Total in DB: {database.count_posts()}"
        )
    except LoginRequiredError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1) from e
    finally:
        database.close()


@app.command()
def matches(
    config: Annotated[
        Path,
        typer.Option("--config", "-c", help="Path to config.yaml"),
    ] = DEFAULT_CONFIG_PATH,
    days: Annotated[
        Optional[int],
        typer.Option("--days", help="Only posts scraped within last N days"),
    ] = None,
    db_path: Annotated[
        Path,
        typer.Option("--db", help="SQLite database path"),
    ] = DEFAULT_DB_PATH,
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help="Log why each post matched or was skipped; show full text in table",
        is_flag=True,
    ),
) -> None:
    """Show posts matching your keyword criteria."""
    try:
        cfg = load_config(config)
    except FileNotFoundError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1) from e

    max_days = days if days is not None else cfg.scrape.max_days
    database = Database(db_path)
    try:
        posts = database.list_posts_since(max_days)

        if verbose:
            log_step(f"Evaluating {len(posts)} posts from the last {max_days} days")

        evaluated = evaluate_posts(posts, cfg.match)
        scored = [e.scored for e in evaluated if e.scored]

        if verbose:
            for item in evaluated:
                if item.scored:
                    log_match(item.reason, item.post.text)
                else:
                    log_skip(item.reason, item.post.text)
            skipped = len(evaluated) - len(scored)
            console.print(
                f"[dim]Summary: {len(scored)} matched, {skipped} skipped[/dim]\n"
            )

        if not scored:
            console.print(
                f"[yellow]No matches[/yellow] in the last {max_days} days "
                f"({len(posts)} posts scraped). Try `flat-finder scrape` or adjust keywords in config.yaml."
            )
            raise typer.Exit(0)

        table = Table(title=f"Matches ({len(scored)} found)")
        table.add_column("Score", style="cyan", justify="right")
        table.add_column("Group", style="magenta")
        table.add_column("Snippet", style="white")
        table.add_column("Link", style="blue")

        for item in scored:
            text = item.post.text.replace("\n", " ")
            if verbose:
                snippet = text
            else:
                snippet = text[:120] + ("..." if len(text) > 120 else "")

            link = item.post.post_url or item.post.id
            table.add_row(
                str(item.score),
                group_display_name(item.post.group_url),
                snippet,
                link,
            )

        console.print(table)
    finally:
        database.close()


if __name__ == "__main__":
    app()