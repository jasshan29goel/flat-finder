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
    posted_at: Optional[str] = None  # ISO-8601 UTC time the post was created


SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,
    group_url TEXT NOT NULL,
    text TEXT NOT NULL,
    post_url TEXT,
    scraped_at TEXT NOT NULL,
    posted_label TEXT,
    posted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_scraped ON posts(scraped_at);
"""

# Filter and sort posts by when they were actually written, falling back to
# scrape time for rows that have no extracted creation time.
_EFFECTIVE_TIME = "COALESCE(posted_at, scraped_at)"

_SELECT_COLS = "id, group_url, text, post_url, scraped_at, posted_label, posted_at"


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(SCHEMA)
        self._migrate()
        # The posted_at index is created after migration so it also works on
        # databases that predate the column.
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_posts_posted ON posts(posted_at)"
        )
        self._conn.commit()

    def _migrate(self) -> None:
        columns = [row[1] for row in self._conn.execute("PRAGMA table_info(posts)")]
        if "posted_at" not in columns:
            self._conn.execute("ALTER TABLE posts ADD COLUMN posted_at TEXT")
            # Older rows stored the ISO creation time in posted_label; reuse it
            # so existing data becomes correct without a re-scrape. The LIKE
            # guard only copies values that actually look like a timestamp.
            self._conn.execute(
                "UPDATE posts SET posted_at = posted_label "
                "WHERE posted_at IS NULL AND posted_label LIKE '____-__-__T%'"
            )

    def close(self) -> None:
        self._conn.close()

    def upsert_post(self, post: Post) -> bool:
        """Insert or update a post. Returns True if newly inserted."""
        cur = self._conn.execute("SELECT id FROM posts WHERE id = ?", (post.id,))
        exists = cur.fetchone() is not None
        self._conn.execute(
            """
            INSERT INTO posts (id, group_url, text, post_url, scraped_at, posted_label, posted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                group_url = excluded.group_url,
                text = excluded.text,
                post_url = excluded.post_url,
                scraped_at = excluded.scraped_at,
                posted_label = excluded.posted_label,
                posted_at = excluded.posted_at
            """,
            (
                post.id,
                post.group_url,
                post.text,
                post.post_url,
                post.scraped_at,
                post.posted_label,
                post.posted_at,
            ),
        )
        self._conn.commit()
        return not exists

    def list_posts_since(self, max_days: int) -> List[Post]:
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_days)
        cutoff_iso = cutoff.isoformat()
        rows = self._conn.execute(
            f"""
            SELECT {_SELECT_COLS}
            FROM posts
            WHERE {_EFFECTIVE_TIME} >= ?
            ORDER BY {_EFFECTIVE_TIME} DESC
            """,
            (cutoff_iso,),
        ).fetchall()
        return [_row_to_post(row) for row in rows]

    def list_all_posts(self) -> List[Post]:
        rows = self._conn.execute(
            f"""
            SELECT {_SELECT_COLS}
            FROM posts
            ORDER BY {_EFFECTIVE_TIME} DESC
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
        posted_at=row["posted_at"],
    )