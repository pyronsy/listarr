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
CREATE TABLE IF NOT EXISTS lists (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    description TEXT NOT NULL DEFAULT '', created_at TEXT, parent_id INTEGER
);
CREATE TABLE IF NOT EXISTS list_items (
    list_id INTEGER NOT NULL, library_key TEXT NOT NULL, rating_key TEXT NOT NULL, added_at TEXT,
    PRIMARY KEY (list_id, library_key, rating_key)
);
CREATE INDEX IF NOT EXISTS list_items_by_title ON list_items (library_key, rating_key);
CREATE TABLE IF NOT EXISTS wanted (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, title TEXT NOT NULL, year INTEGER,
    overview TEXT NOT NULL DEFAULT '', poster TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
    imdb_id TEXT NOT NULL DEFAULT '', tmdb_id TEXT NOT NULL DEFAULT '', tvdb_id TEXT NOT NULL DEFAULT '', added_at TEXT,
    requested_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS plex_collections (
    list_id INTEGER NOT NULL, library_key TEXT NOT NULL, collection_key TEXT NOT NULL, title TEXT NOT NULL,
    poster_sig TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (list_id, library_key)
);
CREATE TABLE IF NOT EXISTS list_poster_urls (list_id INTEGER PRIMARY KEY, url TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS list_posters (
    list_id INTEGER PRIMARY KEY, mime TEXT NOT NULL, data BLOB NOT NULL, sig TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS list_wanted (
    list_id INTEGER NOT NULL, wanted_id INTEGER NOT NULL, added_at TEXT,
    PRIMARY KEY (list_id, wanted_id)
);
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
        _upgrade(c)


def _upgrade(c):
    """A database from an older Listarr may already have a 'lists' table with fewer columns (the first
    version made one), and CREATE TABLE IF NOT EXISTS leaves it alone. Add what's missing."""
    wanted = {r["name"] for r in c.execute("PRAGMA table_info(wanted)")}
    if "requested_at" not in wanted:
        c.execute("ALTER TABLE wanted ADD COLUMN requested_at TEXT NOT NULL DEFAULT ''")
    if "poster_sig" not in {r["name"] for r in c.execute("PRAGMA table_info(plex_collections)")}:
        c.execute("ALTER TABLE plex_collections ADD COLUMN poster_sig TEXT NOT NULL DEFAULT ''")
    have = {r["name"] for r in c.execute("PRAGMA table_info(lists)")}
    for col, decl in (("description", "TEXT NOT NULL DEFAULT ''"), ("created_at", "TEXT"), ("parent_id", "INTEGER")):
        if col not in have:
            c.execute(f"ALTER TABLE lists ADD COLUMN {col} {decl}")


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
            c.execute(f"DELETE FROM plex_collections WHERE library_key NOT IN ({marks})", keys)
            c.execute(f"DELETE FROM libraries WHERE key NOT IN ({marks})", keys)
        else:
            c.execute("DELETE FROM titles")
            c.execute("DELETE FROM libraries")


def clear_all():
    with db() as c:
        c.execute("DELETE FROM plex_collections")
        c.execute("DELETE FROM titles")
        c.execute("DELETE FROM libraries")


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _filter(list_filter: str):
    """SQL for 'in this list', 'not in this list' (not-<id>) or 'in no list at all'. Titles are aliased as t."""
    if list_filter == "none":
        return (" AND NOT EXISTS (SELECT 1 FROM list_items li WHERE li.library_key = t.library_key "
                "AND li.rating_key = t.rating_key)"), []
    if list_filter.startswith("not-") and list_filter[4:].isdigit():
        return (" AND NOT EXISTS (SELECT 1 FROM list_items li WHERE li.library_key = t.library_key "
                "AND li.rating_key = t.rating_key AND li.list_id = ?)"), [int(list_filter[4:])]
    if list_filter.isdigit():
        return (" AND EXISTS (SELECT 1 FROM list_items li WHERE li.library_key = t.library_key "
                "AND li.rating_key = t.rating_key AND li.list_id = ?)"), [int(list_filter)]
    return "", []


def _hide(hide) -> tuple:
    """SQL that leaves out titles that are in any of the given lists; "all" leaves out titles that are in any list."""
    if hide == "all":
        return (" AND NOT EXISTS (SELECT 1 FROM list_items lh WHERE lh.library_key = t.library_key "
                "AND lh.rating_key = t.rating_key)"), []
    ids = [int(i) for i in hide or ()]
    if not ids:
        return "", []
    return (" AND NOT EXISTS (SELECT 1 FROM list_items lh WHERE lh.library_key = t.library_key "
            "AND lh.rating_key = t.rating_key AND lh.list_id IN (" + ",".join("?" * len(ids)) + "))"), ids


def _libs(key) -> tuple:
    """SQL and arguments for one library key or a list of them."""
    keys = [key] if isinstance(key, str) else list(key)
    return "t.library_key IN (" + ",".join("?" * len(keys)) + ")", keys


def titles(key, q: str = "", offset: int = 0, limit: int = 60, list_filter: str = "", hide=()) -> list:
    """Titles of one library (key) or several (a list of keys), by name. hide: list ids whose titles are left out."""
    extra, args = _filter(list_filter)
    h_sql, h_args = _hide(hide)
    extra, args = extra + h_sql, [*args, *h_args]
    libs, lib_args = _libs(key)
    with db() as c:
        rows = c.execute(
            f"SELECT t.* FROM titles t WHERE {libs} AND t.title LIKE ? ESCAPE '\\'" + extra +
            " ORDER BY t.title COLLATE NOCASE, t.library_key, t.rating_key LIMIT ? OFFSET ?",
            [*lib_args, _like(q), *args, limit, offset],
        )
        return [dict(r) for r in rows]


def count_titles(key, q: str = "", list_filter: str = "", hide=()) -> int:
    extra, args = _filter(list_filter)
    h_sql, h_args = _hide(hide)
    extra, args = extra + h_sql, [*args, *h_args]
    libs, lib_args = _libs(key)
    with db() as c:
        return c.execute(
            f"SELECT COUNT(*) FROM titles t WHERE {libs} AND t.title LIKE ? ESCAPE '\\'" + extra,
            [*lib_args, _like(q), *args],
        ).fetchone()[0]


# ---- lists ---------------------------------------------------------------------

def _arrange(rows: list) -> list:
    """Order lists so each sub-list follows its parent, and add path ('Parent / Child'), depth and sub-list count."""
    by = {r["id"]: r for r in rows}

    def chain(r):
        names, seen, cur = [], set(), r
        while cur and cur["id"] not in seen:
            seen.add(cur["id"])
            names.append(cur)
            cur = by.get(cur["parent_id"])
        return list(reversed(names))

    kids: dict = {}
    for r in rows:
        r["parent_id"] = r["parent_id"] if r["parent_id"] in by and r["parent_id"] != r["id"] else None
        if r["parent_id"]:
            kids[r["parent_id"]] = kids.get(r["parent_id"], 0) + 1
    for r in rows:
        c = chain(r)
        r["path"] = " / ".join(x["name"] for x in c)
        r["depth"] = len(c) - 1
        r["sublists"] = kids.get(r["id"], 0)
        r["_key"] = tuple(x["name"].lower() for x in c)
    rows.sort(key=lambda r: r["_key"])
    for r in rows:
        del r["_key"]
    return rows


def lists() -> list:
    with db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT l.id, l.name, l.description, l.parent_id, COUNT(li.rating_key) + "
            "(SELECT COUNT(*) FROM list_wanted lw WHERE lw.list_id = l.id) AS item_count FROM lists l "
            "LEFT JOIN list_items li ON li.list_id = l.id GROUP BY l.id")]
    return _arrange(rows)


def get_list(list_id: int):
    return next((l for l in lists() if l["id"] == list_id), None)


def descendants(list_id: int) -> set:
    everything = lists()
    found, frontier = set(), {list_id}
    while frontier:
        frontier = {l["id"] for l in everything if l["parent_id"] in frontier} - found - {list_id}
        found |= frontier
    return found


def create_list(name: str, description: str = "", parent_id=None):
    """Returns (id, created). A list that already has this name (any capitalisation) is reused.
    parent_id makes it a sub-list of that list (ignored if there is no such list)."""
    with db() as c:
        row = c.execute("SELECT id FROM lists WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
        if row:
            return row["id"], False
        if parent_id is not None and not c.execute("SELECT 1 FROM lists WHERE id = ?", (parent_id,)).fetchone():
            parent_id = None
        try:
            cur = c.execute("INSERT INTO lists (name, description, created_at, parent_id) VALUES (?,?,datetime('now'),?)",
                            (name, description, parent_id))
        except sqlite3.IntegrityError:  # someone created it a moment ago (e.g. a double click)
            row = c.execute("SELECT id FROM lists WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
            return row["id"], False
        return cur.lastrowid, True


def set_parent(list_id: int, parent_id) -> bool:
    """Move a list under another list, or to the top level (parent_id None). False if that would put a list inside itself."""
    if parent_id is not None and (parent_id == list_id or parent_id in descendants(list_id)):
        return False
    with db() as c:
        if parent_id is not None and not c.execute("SELECT 1 FROM lists WHERE id = ?", (parent_id,)).fetchone():
            return False
        c.execute("UPDATE lists SET parent_id = ? WHERE id = ?", (parent_id, list_id))
    return True


def rename_list(list_id: int, name: str, description=None) -> bool:
    try:
        with db() as c:
            if c.execute("SELECT 1 FROM lists WHERE name = ? COLLATE NOCASE AND id != ?", (name, list_id)).fetchone():
                return False
            if description is None:
                c.execute("UPDATE lists SET name = ? WHERE id = ?", (name, list_id))
            else:
                c.execute("UPDATE lists SET name = ?, description = ? WHERE id = ?", (name, description, list_id))
        return True
    except sqlite3.IntegrityError:  # another list already has that name
        return False


def delete_list(list_id: int):
    with db() as c:
        # its sub-lists move up to its parent; only this list's own entries are removed
        c.execute("UPDATE lists SET parent_id = (SELECT parent_id FROM lists WHERE id = ?) WHERE parent_id = ?", (list_id, list_id))
        c.execute("DELETE FROM list_items WHERE list_id = ?", (list_id,))
        c.execute("DELETE FROM list_wanted WHERE list_id = ?", (list_id,))
        c.execute("DELETE FROM list_posters WHERE list_id = ?", (list_id,))
        c.execute("DELETE FROM list_poster_urls WHERE list_id = ?", (list_id,))
        c.execute("DELETE FROM lists WHERE id = ?", (list_id,))
        _drop_orphans(c)


def add_to_list(list_id: int, library_key: str, rating_keys) -> tuple:
    """Add titles to a list. Only titles that really exist in that library are added. Returns (added, already_there)."""
    keys = list(dict.fromkeys(str(k) for k in rating_keys))[:500]
    if not keys:
        return 0, 0
    marks = ",".join("?" * len(keys))
    with db() as c:
        valid = [r["rating_key"] for r in c.execute(
            f"SELECT rating_key FROM titles WHERE library_key = ? AND rating_key IN ({marks})", [library_key, *keys])]
        added = 0
        for rk in valid:
            added += c.execute(
                "INSERT OR IGNORE INTO list_items (list_id, library_key, rating_key, added_at) VALUES (?,?,?,datetime('now'))",
                (list_id, library_key, rk)).rowcount
        return added, len(valid) - added


def remove_from_list(list_id: int, library_key: str, rating_keys) -> int:
    keys = list(dict.fromkeys(str(k) for k in rating_keys))[:500]
    if not keys:
        return 0
    marks = ",".join("?" * len(keys))
    with db() as c:
        return c.execute(
            f"DELETE FROM list_items WHERE list_id = ? AND library_key = ? AND rating_key IN ({marks})",
            [list_id, library_key, *keys]).rowcount


def _not_in(exclude, alias="li") -> tuple:
    """SQL that leaves out list entries which are also in any of the given lists."""
    ids = [int(i) for i in exclude or ()]
    if not ids:
        return "", []
    return (f" AND NOT EXISTS (SELECT 1 FROM list_items ex WHERE ex.library_key = {alias}.library_key "
            f"AND ex.rating_key = {alias}.rating_key AND ex.list_id IN (" + ",".join("?" * len(ids)) + "))"), ids


def count_list(list_id: int, exclude=()) -> int:
    extra, args = _not_in(exclude)
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM list_items li WHERE li.list_id = ?" + extra, [list_id, *args]).fetchone()[0]


def list_titles(list_id: int, offset: int = 0, limit: int = 60, exclude=()) -> list:
    """The titles in a list. Titles that have left the server still show (title is None) so they can be removed."""
    extra, args = _not_in(exclude)
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT li.library_key, li.rating_key, t.title, t.year, t.thumb, t.imdb_id, t.tmdb_id, t.tvdb_id, "
            "lb.title AS library_title, lb.type AS library_type "
            "FROM list_items li "
            "LEFT JOIN titles t ON t.library_key = li.library_key AND t.rating_key = li.rating_key "
            "LEFT JOIN libraries lb ON lb.key = li.library_key "
            "WHERE li.list_id = ?" + extra + " ORDER BY (t.title IS NULL), t.title COLLATE NOCASE LIMIT ? OFFSET ?",
            [list_id, *args, limit, offset])]


def list_entries(list_id: int, offset: int = 0, limit: int = 60, sort: str = "title", desc: bool = False, exclude=()) -> list:
    """Everything on a list, titles in the library and titles not in it yet, as one list sorted by title or year.
    Titles with no name (gone from the server) or no year always come last."""
    extra, args = _not_in(exclude)
    ids = [int(i) for i in exclude or ()]
    w_extra = (" AND NOT EXISTS (SELECT 1 FROM list_wanted ex WHERE ex.wanted_id = w.id AND ex.list_id IN ("
               + ",".join("?" * len(ids)) + "))") if ids else ""
    way = "DESC" if desc else "ASC"
    order = ("(year IS NULL), year " + way + ", title COLLATE NOCASE") if sort == "year" else ("title COLLATE NOCASE " + way)
    sql = ("SELECT * FROM ("
           "SELECT 0 AS is_wanted, li.library_key AS library_key, li.rating_key AS rating_key, 0 AS wanted_id, "
           "t.title AS title, t.year AS year, t.thumb AS thumb, '' AS poster, t.imdb_id AS imdb_id, t.tmdb_id AS tmdb_id, "
           "t.tvdb_id AS tvdb_id, lb.title AS library_title, lb.type AS kind, '' AS requested_at "
           "FROM list_items li LEFT JOIN titles t ON t.library_key = li.library_key AND t.rating_key = li.rating_key "
           "LEFT JOIN libraries lb ON lb.key = li.library_key WHERE li.list_id = ?" + extra +
           " UNION ALL "
           "SELECT 1, '', '', w.id, w.title, w.year, '', w.poster, w.imdb_id, w.tmdb_id, w.tvdb_id, "
           "CASE w.kind WHEN 'show' THEN 'TV shows' ELSE 'Movies' END, w.kind, w.requested_at "
           "FROM wanted w JOIN list_wanted lw ON lw.wanted_id = w.id WHERE lw.list_id = ?" + w_extra +
           ") ORDER BY (title IS NULL), " + order + ", title COLLATE NOCASE, is_wanted, rating_key, wanted_id LIMIT ? OFFSET ?")
    with db() as c:
        return [dict(r) for r in c.execute(sql, [list_id, *args, list_id, *ids, limit, offset])]


def memberships(library_key: str, rating_keys) -> dict:
    """rating_key -> the lists that title is in."""
    keys = [str(k) for k in rating_keys]
    if not keys:
        return {}
    marks = ",".join("?" * len(keys))
    out: dict = {}
    with db() as c:
        for r in c.execute(
            f"SELECT li.rating_key, l.id, l.name FROM list_items li JOIN lists l ON l.id = li.list_id "
            f"WHERE li.library_key = ? AND li.rating_key IN ({marks}) ORDER BY l.name COLLATE NOCASE",
            [library_key, *keys]):
            out.setdefault(r["rating_key"], []).append({"id": r["id"], "name": r["name"]})
    return out


def memberships_for(pairs) -> dict:
    """(library_key, rating_key) -> the lists that title is in, for titles from any libraries."""
    out: dict = {}
    for lib in {p[0] for p in pairs}:
        for rk, ls in memberships(lib, [p[1] for p in pairs if p[0] == lib]).items():
            out[(lib, rk)] = ls
    return out


def clear_memberships():
    """Forget which titles are in which lists (the lists themselves stay). Used when a different server is linked."""
    with db() as c:
        c.execute("DELETE FROM plex_collections")
        c.execute("DELETE FROM list_items")


def thumb_for(rating_key: str) -> str:
    with db() as c:
        row = c.execute("SELECT thumb FROM titles WHERE rating_key = ? AND thumb != '' LIMIT 1", (rating_key,)).fetchone()
        return row["thumb"] if row else ""


# ---- titles that aren't in the library yet ---------------------------------------------------------

_ID_FIELDS = ("imdb_id", "tmdb_id", "tvdb_id")


def _ids_clause(item, table_alias=""):
    parts, args = [], []
    for f in _ID_FIELDS:
        if item[f]:
            parts.append(f"{table_alias}{f} = ?")
            args.append(item[f])
    return (" OR ".join(parts), args) if parts else ("0", [])


def _match_library(c, item):
    cond, args = _ids_clause(item)
    return c.execute(f"SELECT library_key, rating_key FROM titles WHERE kind = ? AND ({cond}) "
                     "ORDER BY library_key, rating_key LIMIT 1", [item["kind"], *args]).fetchone()


def library_matches(items) -> dict:
    """index in items -> {library_key, rating_key, title} for results that are already in a library."""
    out = {}
    with db() as c:
        for n, item in enumerate(items):
            cond, args = _ids_clause(item, "t.")
            row = c.execute(
                f"SELECT t.library_key, t.rating_key, t.title FROM titles t WHERE t.kind = ? AND ({cond}) "
                "ORDER BY t.library_key, t.rating_key LIMIT 1", [item["kind"], *args]).fetchone()
            if row:
                out[n] = dict(row)
    return out


def _drop_orphans(c):
    c.execute("DELETE FROM wanted WHERE id NOT IN (SELECT wanted_id FROM list_wanted)")


def add_external(list_id: int, item: dict) -> tuple:
    """Put a title from a search on a list. Returns ('library' | 'wanted', newly_added).
    A title that is already in the library goes on the list as the library title itself."""
    with db() as c:
        m = _match_library(c, item)
        if m:
            n = c.execute("INSERT OR IGNORE INTO list_items (list_id, library_key, rating_key, added_at) "
                          "VALUES (?,?,?,datetime('now'))", (list_id, m["library_key"], m["rating_key"])).rowcount
            return "library", bool(n)
        cond, args = _ids_clause(item)
        row = c.execute(f"SELECT id FROM wanted WHERE kind = ? AND ({cond}) LIMIT 1", [item["kind"], *args]).fetchone()
        if row:
            wid = row["id"]
            for f in (*_ID_FIELDS, "overview", "poster"):  # keep what we knew, fill in what's new
                c.execute(f"UPDATE wanted SET {f} = ? WHERE id = ? AND {f} = ''", (item[f], wid))
        else:
            wid = c.execute(
                "INSERT INTO wanted (kind, title, year, overview, poster, source, imdb_id, tmdb_id, tvdb_id, added_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,datetime('now'))",
                (item["kind"], item["title"], item["year"], item["overview"], item["poster"], item["source"],
                 item["imdb_id"], item["tmdb_id"], item["tvdb_id"])).lastrowid
        n = c.execute("INSERT OR IGNORE INTO list_wanted (list_id, wanted_id, added_at) VALUES (?,?,datetime('now'))",
                      (list_id, wid)).rowcount
        return "wanted", bool(n)


def list_wanted(list_id: int, exclude=()) -> list:
    """Saved (not-yet-in-library) titles on a list; exclude: leave out those also on any of these lists."""
    ids = [int(i) for i in exclude or ()]
    extra = (" AND NOT EXISTS (SELECT 1 FROM list_wanted ex WHERE ex.wanted_id = w.id AND ex.list_id IN ("
             + ",".join("?" * len(ids)) + "))") if ids else ""
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT w.* FROM wanted w JOIN list_wanted lw ON lw.wanted_id = w.id WHERE lw.list_id = ?" + extra +
            " ORDER BY w.title COLLATE NOCASE", [list_id, *ids])]


def remove_wanted(list_id: int, wanted_ids) -> int:
    ids = [int(i) for i in wanted_ids]
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    with db() as c:
        n = c.execute(f"DELETE FROM list_wanted WHERE list_id = ? AND wanted_id IN ({marks})", [list_id, *ids]).rowcount
        _drop_orphans(c)
        return n


def reconcile() -> int:
    """Wanted titles that have now reached the library become real list entries. Returns how many arrived."""
    arrived = 0
    with db() as c:
        for w in c.execute("SELECT * FROM wanted").fetchall():
            m = _match_library(c, w)
            if not m:
                continue
            for lw in c.execute("SELECT list_id FROM list_wanted WHERE wanted_id = ?", (w["id"],)).fetchall():
                c.execute("INSERT OR IGNORE INTO list_items (list_id, library_key, rating_key, added_at) "
                          "VALUES (?,?,?,datetime('now'))", (lw["list_id"], m["library_key"], m["rating_key"]))
            c.execute("DELETE FROM list_wanted WHERE wanted_id = ?", (w["id"],))
            c.execute("DELETE FROM wanted WHERE id = ?", (w["id"],))
            arrived += 1
    return arrived


def lists_for(items) -> dict:
    """index in items -> the lists that title is on (as a library title or as a saved, not-yet-arrived one)."""
    out = {}
    with db() as c:
        for n, item in enumerate(items):
            seen = {}
            m = _match_library(c, item)
            if m:
                for r in c.execute("SELECT l.id, l.name FROM list_items li JOIN lists l ON l.id = li.list_id "
                                   "WHERE li.library_key = ? AND li.rating_key = ?", (m["library_key"], m["rating_key"])):
                    seen[r["id"]] = r["name"]
            cond, args = _ids_clause(item)
            for r in c.execute(f"SELECT l.id, l.name FROM wanted w JOIN list_wanted lw ON lw.wanted_id = w.id "
                               f"JOIN lists l ON l.id = lw.list_id WHERE w.kind = ? AND ({cond})", [item["kind"], *args]):
                seen[r["id"]] = r["name"]
            if seen:
                out[n] = [{"id": i, "name": nm} for i, nm in sorted(seen.items(), key=lambda kv: kv[1].lower())]
    return out


def mark_requested(wanted_id: int):
    with db() as c:
        c.execute("UPDATE wanted SET requested_at = datetime('now') WHERE id = ?", (wanted_id,))


def set_wanted_tmdb(wanted_id: int, tmdb_id: str):
    with db() as c:
        c.execute("UPDATE wanted SET tmdb_id = ? WHERE id = ? AND tmdb_id = ''", (tmdb_id, wanted_id))


def add_wanted_to_list(list_id: int, wanted_ids) -> tuple:
    """Put saved (not-yet-in-library) titles on another list. Returns (added, already_there)."""
    ids = list(dict.fromkeys(int(i) for i in wanted_ids))[:500]
    if not ids:
        return 0, 0
    marks = ",".join("?" * len(ids))
    with db() as c:
        valid = [r["id"] for r in c.execute(f"SELECT id FROM wanted WHERE id IN ({marks})", ids)]
        added = sum(c.execute("INSERT OR IGNORE INTO list_wanted (list_id, wanted_id, added_at) VALUES (?,?,datetime('now'))",
                              (list_id, w)).rowcount for w in valid)
        return added, len(valid) - added


# ---- Plex collections made from lists --------------------------------------------------------------

def collection_targets(library_key: str) -> dict:
    """{list_id: (name, set of rating keys)} for lists that have titles in this library.
    A title in a sub-list also counts for every list above it, so it ends up in each of their collections."""
    with db() as c:
        parent = {r["id"]: r["parent_id"] for r in c.execute("SELECT id, parent_id FROM lists")}
        out = {}
        for r in c.execute(
                "SELECT l.id, l.name, li.rating_key FROM list_items li JOIN lists l ON l.id = li.list_id "
                "JOIN titles t ON t.library_key = li.library_key AND t.rating_key = li.rating_key "
                "WHERE li.library_key = ?", (library_key,)):
            lid, seen = r["id"], set()
            while lid is not None and lid not in seen and lid in parent:  # walk up; the seen set guards against a loop
                seen.add(lid)
                names = c.execute("SELECT name FROM lists WHERE id = ?", (lid,)).fetchone()["name"]
                out.setdefault(lid, (names, set()))[1].add(r["rating_key"])
                lid = parent[lid]
        return out


def collection_rows(library_key: str) -> dict:
    """{list_id: (collection_key, title, poster_sig)} for collections Listarr made in this library."""
    with db() as c:
        return {r["list_id"]: (r["collection_key"], r["title"], r["poster_sig"]) for r in c.execute(
            "SELECT * FROM plex_collections WHERE library_key = ?", (library_key,))}


def save_collection(list_id: int, library_key: str, collection_key: str, title: str, poster_sig: str = ""):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO plex_collections (list_id, library_key, collection_key, title, poster_sig) "
                  "VALUES (?, ?, ?, ?, ?)", (list_id, library_key, collection_key, title, poster_sig))


def forget_collection(list_id: int, library_key: str):
    with db() as c:
        c.execute("DELETE FROM plex_collections WHERE list_id = ? AND library_key = ?", (list_id, library_key))


# ---- custom list posters (pushed to Plex as the collection poster) -----------------------------------

MAX_POSTER = 5 * 1024 * 1024


def image_type(data: bytes) -> str:
    """The real type of an image from its first bytes (never from the file name or what the browser claimed)."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def set_poster(list_id: int, data: bytes) -> bool:
    """Save a poster for a list. False if it isn't a JPEG, PNG or WebP image under 5 MB."""
    import hashlib
    mime = image_type(data)
    if not mime or len(data) > MAX_POSTER or not get_list(list_id):
        return False
    with db() as c:
        c.execute("INSERT OR REPLACE INTO list_posters VALUES (?, ?, ?, ?)", (list_id, mime, data, hashlib.sha1(data).hexdigest()))
    return True


def get_poster(list_id: int):
    """(mime, bytes, sig) or None."""
    with db() as c:
        r = c.execute("SELECT mime, data, sig FROM list_posters WHERE list_id = ?", (list_id,)).fetchone()
        return (r["mime"], bytes(r["data"]), r["sig"]) if r else None


def has_poster(list_id: int) -> bool:
    with db() as c:
        return c.execute("SELECT 1 FROM list_posters WHERE list_id = ?", (list_id,)).fetchone() is not None


def remove_poster(list_id: int):
    with db() as c:
        c.execute("DELETE FROM list_posters WHERE list_id = ?", (list_id,))


def set_poster_url(list_id: int, url: str):
    """Remember a web link to download the list's poster from on each sync ('' forgets it)."""
    with db() as c:
        if url:
            c.execute("INSERT OR REPLACE INTO list_poster_urls VALUES (?, ?)", (list_id, url))
        else:
            c.execute("DELETE FROM list_poster_urls WHERE list_id = ?", (list_id,))


def get_poster_url(list_id: int) -> str:
    with db() as c:
        r = c.execute("SELECT url FROM list_poster_urls WHERE list_id = ?", (list_id,)).fetchone()
        return r["url"] if r else ""


def poster_urls() -> dict:
    """{list_id: (name, url)} for lists that have a poster link."""
    with db() as c:
        return {r["id"]: (r["name"], r["url"]) for r in c.execute(
            "SELECT l.id, l.name, p.url FROM list_poster_urls p JOIN lists l ON l.id = p.list_id")}


# ---- the Missing page: every saved title that isn't in the library yet ----------------------------------

def missing_count() -> int:
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM wanted").fetchone()[0]


def missing_entries(offset: int = 0, limit: int = 60) -> list:
    """Saved titles not in the library, by name, each with the lists it is on: [{..., lists: [{id, name}]}]."""
    with db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM wanted ORDER BY title COLLATE NOCASE, id LIMIT ? OFFSET ?", (limit, offset))]
        if rows:
            ids = [r["id"] for r in rows]
            by = {}
            for r in c.execute("SELECT lw.wanted_id, l.id, l.name FROM list_wanted lw JOIN lists l ON l.id = lw.list_id "
                               "WHERE lw.wanted_id IN (" + ",".join("?" * len(ids)) + ") ORDER BY l.name COLLATE NOCASE", ids):
                by.setdefault(r["wanted_id"], []).append({"id": r["id"], "name": r["name"]})
            for r in rows:
                r["lists"] = by.get(r["id"], [])
        return rows


def missing_by_id(wanted_ids) -> list:
    ids = list(dict.fromkeys(int(i) for i in wanted_ids))[:500]
    if not ids:
        return []
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM wanted WHERE id IN (" + ",".join("?" * len(ids)) + ") ORDER BY title COLLATE NOCASE", ids)]


def missing_unrequested() -> list:
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM wanted WHERE requested_at = '' ORDER BY title COLLATE NOCASE, id")]


def delete_wanted(wanted_ids) -> int:
    """Take saved titles off every list they are on and forget them."""
    ids = list(dict.fromkeys(int(i) for i in wanted_ids))[:500]
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    with db() as c:
        c.execute(f"DELETE FROM list_wanted WHERE wanted_id IN ({marks})", ids)
        return c.execute(f"DELETE FROM wanted WHERE id IN ({marks})", ids).rowcount
