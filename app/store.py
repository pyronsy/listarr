"""The local copy of what is on the Plex server (SQLite)."""
import os
import sqlite3
from contextlib import contextmanager

from . import config

PATH = os.path.join(config.DATA_DIR, "listarr.db")
SCHEMA = """
CREATE TABLE IF NOT EXISTS libraries (
    key TEXT PRIMARY KEY, title TEXT NOT NULL, type TEXT NOT NULL,
    item_count INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL DEFAULT 0, synced_at TEXT
);
CREATE TABLE IF NOT EXISTS titles (
    library_key TEXT NOT NULL, rating_key TEXT NOT NULL, title TEXT NOT NULL,
    year INTEGER, kind TEXT, thumb TEXT, added_at INTEGER,
    imdb_id TEXT, tmdb_id TEXT, tvdb_id TEXT,
    PRIMARY KEY (library_key, rating_key)
);
CREATE INDEX IF NOT EXISTS titles_by_name ON titles (library_key, title COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS titles_by_rating_key ON titles (rating_key);
"""


@contextmanager
def db():
    conn = sqlite3.connect(PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        with conn:  # commit on success, roll back on error
            yield conn
    finally:
        conn.close()


def init():
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)


def libraries() -> list:
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM libraries ORDER BY position, title COLLATE NOCASE")]


def library(key: str):
    with db() as c:
        row = c.execute("SELECT * FROM libraries WHERE key = ?", (key,)).fetchone()
        return dict(row) if row else None


def save_library(lib: dict, position: int, items=None, count=0, stamp=""):
    """Add or update a library. When items are given they replace the library's titles."""
    n = len(items) if items is not None else count
    with db() as c:
        c.execute(
            "INSERT INTO libraries (key, title, type, item_count, position, synced_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET title=excluded.title, type=excluded.type, "
            "item_count=excluded.item_count, position=excluded.position, synced_at=excluded.synced_at",
            (lib["key"], lib["title"], lib["type"], n, position, stamp),
        )
        if items is not None:
            c.execute("DELETE FROM titles WHERE library_key = ?", (lib["key"],))
            c.executemany(
                "INSERT OR REPLACE INTO titles (library_key, rating_key, title, year, kind, thumb, added_at, imdb_id, tmdb_id, tvdb_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(lib["key"], i["rating_key"], i["title"], i["year"], i["kind"], i["thumb"], i["added_at"],
                  i["imdb_id"], i["tmdb_id"], i["tvdb_id"]) for i in items],
            )


def drop_missing(keys: list):
    """Forget libraries that no longer exist on the server."""
    with db() as c:
        if keys:
            marks = ",".join("?" * len(keys))
            c.execute(f"DELETE FROM titles WHERE library_key NOT IN ({marks})", keys)
            c.execute(f"DELETE FROM libraries WHERE key NOT IN ({marks})", keys)
        else:
            c.execute("DELETE FROM titles")
            c.execute("DELETE FROM libraries")


def clear_all():
    with db() as c:
        c.execute("DELETE FROM titles")
        c.execute("DELETE FROM libraries")


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def titles(key: str, q: str = "", offset: int = 0, limit: int = 60) -> list:
    with db() as c:
        rows = c.execute(
            "SELECT * FROM titles WHERE library_key = ? AND title LIKE ? ESCAPE '\\' "
            "ORDER BY title COLLATE NOCASE LIMIT ? OFFSET ?",
            (key, _like(q), limit, offset),
        )
        return [dict(r) for r in rows]


def count_titles(key: str, q: str = "") -> int:
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM titles WHERE library_key = ? AND title LIKE ? ESCAPE '\\'",
                         (key, _like(q))).fetchone()[0]


def thumb_for(rating_key: str) -> str:
    with db() as c:
        row = c.execute("SELECT thumb FROM titles WHERE rating_key = ? AND thumb != '' LIMIT 1", (rating_key,)).fetchone()
        return row["thumb"] if row else ""
