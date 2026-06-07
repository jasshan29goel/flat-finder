from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional


@dataclass
class Post:
    id: str
    group_url: str
    text: str
    post_url: Optional[str]
    scraped_at: str
    posted_label: Optional[str]


SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,
    group_url TEXT NOT NULL,
    text TEXT NOT NULL,
    post_url TEXT,
    scraped_at TEXT NOT NULL,
    posted_label TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_scraped ON posts(scraped_at);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def upsert_post(self, post: Post) -> bool:
        """Insert or update a post. Returns True if newly inserted."""
        cur = self._conn.execute("SELECT id FROM posts WHERE id = ?", (post.id,))
        exists = cur.fetchone() is not None
        self._conn.execute(
            """
            INSERT INTO posts (id, group_url, text, post_url, scraped_at, posted_label)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                group_url = excluded.group_url,
                text = excluded.text,
                post_url = excluded.post_url,
                scraped_at = excluded.scraped_at,
                posted_label = excluded.posted_label
            """,
            (
                post.id,
                post.group_url,
                post.text,
                post.post_url,
                post.scraped_at,
                post.posted_label,
            ),
        )
        self._conn.commit()
        return not exists

    def list_posts_since(self, max_days: int) -> List[Post]:
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_days)
        cutoff_iso = cutoff.isoformat()
        rows = self._conn.execute(
            """
            SELECT id, group_url, text, post_url, scraped_at, posted_label
            FROM posts
            WHERE scraped_at >= ?
            ORDER BY scraped_at DESC
            """,
            (cutoff_iso,),
        ).fetchall()
        return [_row_to_post(row) for row in rows]

    def list_all_posts(self) -> List[Post]:
        rows = self._conn.execute(
            """
            SELECT id, group_url, text, post_url, scraped_at, posted_label
            FROM posts
            ORDER BY scraped_at DESC
            """
        ).fetchall()
        return [_row_to_post(row) for row in rows]

    def count_posts(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM posts").fetchone()
        return int(row[0]) if row else 0


def _row_to_post(row: sqlite3.Row) -> Post:
    return Post(
        id=row["id"],
        group_url=row["group_url"],
        text=row["text"],
        post_url=row["post_url"],
        scraped_at=row["scraped_at"],
        posted_label=row["posted_label"],
    )
