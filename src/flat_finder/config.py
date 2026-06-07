from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import yaml

DEFAULT_CONFIG_PATH = Path("config.yaml")
EXAMPLE_CONFIG_PATH = Path("config.example.yaml")
DEFAULT_DB_PATH = Path("flat_finder.db")
BROWSER_DATA_DIR = Path(".browser-data")


@dataclass
class ScrapeConfig:
    scrolls: int = 12
    delay_seconds: float = 2.5
    max_days: int = 14


@dataclass
class MatchConfig:
    location_any: List[str] = field(default_factory=list)
    flatmate_any: List[str] = field(default_factory=list)
    city_any: List[str] = field(default_factory=list)
    exclude_any: List[str] = field(default_factory=list)


@dataclass
class AppConfig:
    groups: List[str] = field(default_factory=list)
    scrape: ScrapeConfig = field(default_factory=ScrapeConfig)
    match: MatchConfig = field(default_factory=MatchConfig)
    db_path: Path = field(default_factory=lambda: DEFAULT_DB_PATH)
    browser_data_dir: Path = field(default_factory=lambda: BROWSER_DATA_DIR)


def _parse_scrape(data: Optional[dict]) -> ScrapeConfig:
    if not data:
        return ScrapeConfig()
    return ScrapeConfig(
        scrolls=int(data.get("scrolls", 12)),
        delay_seconds=float(data.get("delay_seconds", 2.5)),
        max_days=int(data.get("max_days", 14)),
    )


def _parse_match(data: Optional[dict]) -> MatchConfig:
    if not data:
        return MatchConfig()
    return MatchConfig(
        location_any=[str(x).lower() for x in data.get("location_any", [])],
        flatmate_any=[str(x).lower() for x in data.get("flatmate_any", [])],
        city_any=[str(x).lower() for x in data.get("city_any", [])],
        exclude_any=[str(x).lower() for x in data.get("exclude_any", [])],
    )


def load_config(path: Optional[Path] = None) -> AppConfig:
    config_path = path or DEFAULT_CONFIG_PATH
    if not config_path.exists():
        raise FileNotFoundError(
            f"Config not found at {config_path}. "
            f"Copy {EXAMPLE_CONFIG_PATH} to {config_path} and add your group URLs."
        )

    with config_path.open(encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    groups = [str(g).strip() for g in raw.get("groups", []) if g]
    return AppConfig(
        groups=groups,
        scrape=_parse_scrape(raw.get("scrape")),
        match=_parse_match(raw.get("match")),
    )
