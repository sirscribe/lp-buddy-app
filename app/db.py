"""SQLite catalog, transcript segments, and full-text search."""

from __future__ import annotations

import json
import math
import re
import secrets
import sqlite3
import threading
from pathlib import Path

from app.feeds import EpisodeDraft

_LOCK = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS episodes (
  id TEXT PRIMARY KEY,
  show TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  published_at TEXT NOT NULL,
  duration_sec INTEGER NOT NULL,
  audio_url TEXT NOT NULL,
  preacher TEXT,
  participants_json TEXT NOT NULL DEFAULT '[]',
  youtube_id TEXT,
  youtube_title TEXT,
  youtube_duration_sec INTEGER,
  transcript_source TEXT,
  status TEXT NOT NULL,
  error TEXT,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS segments (
  id INTEGER PRIMARY KEY,
  episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
  speaker TEXT,
  raw_label TEXT,
  start_sec REAL NOT NULL,
  end_sec REAL NOT NULL,
  text TEXT NOT NULL,
  embedding BLOB
);
CREATE INDEX IF NOT EXISTS idx_segments_episode ON segments(episode_id);

CREATE TABLE IF NOT EXISTS speaker_labels (
  episode_id TEXT NOT NULL,
  raw_label TEXT NOT NULL,
  display_name TEXT NOT NULL,
  PRIMARY KEY (episode_id, raw_label)
);

CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
  text,
  segment_id UNINDEXED,
  episode_id UNINDEXED,
  tokenize='porter unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(
  title,
  episode_id UNINDEXED,
  tokenize='porter unicode61'
);

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""

ACTIVITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
  id INTEGER PRIMARY KEY,
  asked_at TEXT NOT NULL,
  question TEXT NOT NULL,
  show TEXT NOT NULL,
  time_scope TEXT NOT NULL,
  places INTEGER NOT NULL,
  answer_mode TEXT NOT NULL,
  input_tokens INTEGER,
  output_tokens INTEGER,
  cost_usd REAL,
  drop_reason TEXT,
  answer TEXT,
  sources_json TEXT,
  share_token TEXT
);

CREATE TABLE IF NOT EXISTS link_clicks (
  id INTEGER PRIMARY KEY,
  clicked_at TEXT NOT NULL,
  url TEXT NOT NULL,
  label TEXT NOT NULL,
  source TEXT NOT NULL,
  question TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS log_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""


def _ensure_episode_columns(conn: sqlite3.Connection) -> None:
    names = {row["name"] for row in conn.execute("PRAGMA table_info(episodes)")}
    if "chapters_json" not in names:
        conn.execute("ALTER TABLE episodes ADD COLUMN chapters_json TEXT")
        conn.commit()


def _open(path: Path, schema: str) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=8000")
    conn.executescript(schema)
    return conn


def connect(path: Path) -> sqlite3.Connection:
    conn = _open(path, SCHEMA)
    _ensure_episode_columns(conn)
    return conn


def _ensure_activity_columns(conn: sqlite3.Connection) -> None:
    names = {row["name"] for row in conn.execute("PRAGMA table_info(searches)")}
    changed = False
    for name, column in (
        ("drop_reason", "drop_reason TEXT"),
        ("answer", "answer TEXT"),
        ("sources_json", "sources_json TEXT"),
        ("share_token", "share_token TEXT"),
    ):
        if name not in names:
            conn.execute(f"ALTER TABLE searches ADD COLUMN {column}")
            changed = True
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS searches_share_token ON searches(share_token) WHERE share_token IS NOT NULL"
    )
    conn.commit()


def connect_activity(path: Path) -> sqlite3.Connection:
    conn = _open(path, ACTIVITY_SCHEMA)
    _ensure_activity_columns(conn)
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def migrate_activity(catalog: sqlite3.Connection, activity: sqlite3.Connection) -> dict[str, int]:
    """Copy an existing log out of the catalog once.

    Later catalogs can still contain an old copy of these tables. Those rows
    stay where they are, so a transcript upload cannot add or replace the log.
    """
    copied = {"searches": 0, "link_clicks": 0}
    done = activity.execute("SELECT 1 FROM log_meta WHERE key = 'catalog_imported'").fetchone()
    if done is not None:
        return copied
    if _table_exists(catalog, "searches"):
        rows = catalog.execute(
            """
            SELECT id, asked_at, question, show, time_scope, places, answer_mode,
                   input_tokens, output_tokens, cost_usd
            FROM searches
            """
        ).fetchall()
        for row in rows:
            inserted = activity.execute(
                """
                INSERT OR IGNORE INTO searches (
                  id, asked_at, question, show, time_scope, places, answer_mode,
                  input_tokens, output_tokens, cost_usd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                tuple(row),
            )
            copied["searches"] += inserted.rowcount
    if _table_exists(catalog, "link_clicks"):
        rows = catalog.execute(
            "SELECT id, clicked_at, url, label, source, question FROM link_clicks"
        ).fetchall()
        for row in rows:
            inserted = activity.execute(
                """
                INSERT OR IGNORE INTO link_clicks (
                  id, clicked_at, url, label, source, question
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                tuple(row),
            )
            copied["link_clicks"] += inserted.rowcount
    activity.execute("INSERT INTO log_meta(key, value) VALUES ('catalog_imported', '1')")
    activity.commit()
    return copied


def _claim_catalog(path: Path) -> bool:
    conn = sqlite3.connect(path, timeout=1)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            return False
        conn.commit()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.OperationalError:
            return False
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        side = Path(str(path) + suffix)
        try:
            side.unlink(missing_ok=True)
        except OSError:
            pass
    return True


def _swap_catalog(current: Path, incoming: Path) -> None:
    previous = current.with_name(current.name + ".previous")
    if previous.exists():
        previous.unlink()
    if current.exists():
        current.replace(previous)
        try:
            incoming.replace(current)
        except Exception:
            previous.replace(current)
            raise
        return
    incoming.replace(current)


def prepare_catalog(database_path: Path, activity_path: Path) -> dict:
    """Copy the log into its own file, then accept a staged catalog if one is waiting.

    A staged catalog is ``lp.sqlite.incoming`` beside the live database. It is
    put in place only after the log has been copied, and only when the live
    database is not in use.
    """
    copied = {"searches": 0, "link_clicks": 0}
    if database_path.is_file():
        catalog = connect(database_path)
        activity = connect_activity(activity_path)
        try:
            copied = migrate_activity(catalog, activity)
        finally:
            catalog.close()
            activity.close()
    else:
        connect_activity(activity_path).close()
    incoming = database_path.with_name(database_path.name + ".incoming")
    if not incoming.is_file():
        return {"copied": copied, "catalog": "current"}
    if database_path.is_file() and not _claim_catalog(database_path):
        return {"copied": copied, "catalog": "busy"}
    if _claim_catalog(incoming):
        staged = sqlite3.connect(incoming)
        try:
            staged.execute("DROP TABLE IF EXISTS searches")
            staged.execute("DROP TABLE IF EXISTS link_clicks")
            staged.commit()
        finally:
            staged.close()
    _swap_catalog(database_path, incoming)
    return {"copied": copied, "catalog": "swapped"}


def meta_get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def record_search(
    conn: sqlite3.Connection,
    asked_at: str,
    question: str,
    show: str,
    time_scope: str,
    places: int,
    answer_mode: str,
    input_tokens: int | None,
    output_tokens: int | None,
    cost_usd: float | None,
    drop_reason: str | None = None,
    answer: str = "",
    sources: list | None = None,
) -> int:
    sources_json = None if sources is None else json.dumps(sources, separators=(",", ":"))
    with _LOCK:
        cursor = conn.execute(
            """
            INSERT INTO searches (
              asked_at, question, show, time_scope, places, answer_mode,
              input_tokens, output_tokens, cost_usd, drop_reason, answer, sources_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                asked_at,
                question,
                show,
                time_scope,
                places,
                answer_mode,
                input_tokens,
                output_tokens,
                cost_usd,
                drop_reason,
                answer,
                sources_json,
            ),
        )
        conn.commit()
        return int(cursor.lastrowid)


_SHARE_TOKEN = re.compile(r"^(?=.*[A-Za-z])[A-Za-z0-9_-]{12,64}$")


def get_search(conn: sqlite3.Connection, search_id: int) -> sqlite3.Row | None:
    if search_id < 1:
        return None
    return conn.execute("SELECT * FROM searches WHERE id = ?", (search_id,)).fetchone()


def new_share_token() -> str:
    while True:
        token = secrets.token_urlsafe(9)
        if _SHARE_TOKEN.fullmatch(token):
            return token


def get_search_by_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    if not _SHARE_TOKEN.fullmatch(token or ""):
        return None
    return conn.execute("SELECT * FROM searches WHERE share_token = ?", (token,)).fetchone()


def ensure_share_token(conn: sqlite3.Connection, search_id: int) -> str | None:
    """Mint the public address once. A search that was never shared has none."""
    row = get_search(conn, search_id)
    if row is None or not row["sources_json"]:
        return None
    if row["share_token"]:
        return row["share_token"]
    with _LOCK:
        current = get_search(conn, search_id)
        if current is None or not current["sources_json"]:
            return None
        if current["share_token"]:
            return current["share_token"]
        for _ in range(8):
            token = new_share_token()
            try:
                cursor = conn.execute(
                    "UPDATE searches SET share_token = ? WHERE id = ? AND share_token IS NULL",
                    (token, search_id),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                conn.rollback()
                continue
            if cursor.rowcount:
                return token
        saved = get_search(conn, search_id)
        return saved["share_token"] if saved else None


def _share_path(row: sqlite3.Row) -> str | None:
    if "share_token" not in row.keys():
        return None
    token = row["share_token"]
    if not token:
        return None
    return f"/a/{token}"


def _answer_path(row: sqlite3.Row) -> str | None:
    """Admin link to the saved answer. Opening it does not mint a public share token."""
    if "id" not in row.keys() or "sources_json" not in row.keys():
        return None
    if row["sources_json"] is None:
        return None
    return f"/a/{row['id']}"


def _public_search(row: sqlite3.Row, *, dropped: bool = False) -> dict:
    share_path = _share_path(row)
    answer_path = _answer_path(row)
    if dropped:
        return {
            "asked_at": row["asked_at"],
            "question": row["question"],
            "places": row["places"],
            "drop_reason": row["drop_reason"],
            "share_path": share_path,
            "answer_path": answer_path,
        }
    return {
        "id": row["id"],
        "asked_at": row["asked_at"],
        "question": row["question"],
        "show": row["show"],
        "time_scope": row["time_scope"],
        "places": row["places"],
        "answer_mode": row["answer_mode"],
        "input_tokens": row["input_tokens"],
        "output_tokens": row["output_tokens"],
        "cost_usd": row["cost_usd"],
        "drop_reason": row["drop_reason"],
        "share_path": share_path,
        "answer_path": answer_path,
    }


CATALOG_SHOWS = {"all", "live_free", "sermon"}
CATALOG_LIMITS = {25, 50, 100}
CATALOG_SORTS = {
    "newest": "published_at DESC, title COLLATE NOCASE ASC",
    "oldest": "published_at ASC, title COLLATE NOCASE ASC",
    "title": "title COLLATE NOCASE ASC, published_at DESC",
    "title_desc": "title COLLATE NOCASE DESC, published_at DESC",
    "longest": "duration_sec DESC, published_at DESC",
    "shortest": "duration_sec ASC, published_at DESC",
}


def list_catalog(
    conn: sqlite3.Connection,
    show: str = "all",
    sort: str = "newest",
    page: int = 1,
    limit: int = 50,
) -> dict:
    """Indexed episodes, newest first unless another sort is asked for."""
    if show not in CATALOG_SHOWS or sort not in CATALOG_SORTS or limit not in CATALOG_LIMITS or page < 1:
        raise ValueError("That is not a catalog option.")
    where = "status = 'indexed'"
    params: list = []
    if show != "all":
        where += " AND show = ?"
        params.append(show)
    total = conn.execute(f"SELECT COUNT(*) AS n FROM episodes WHERE {where}", params).fetchone()["n"]
    pages = math.ceil(total / limit) if total else 0
    rows = conn.execute(
        f"""
        SELECT id, show, title, published_at, duration_sec, preacher, participants_json, youtube_id
        FROM episodes
        WHERE {where}
        ORDER BY {CATALOG_SORTS[sort]}
        LIMIT ? OFFSET ?
        """,
        (*params, limit, (page - 1) * limit),
    ).fetchall()
    episodes = []
    for row in rows:
        episodes.append(
            {
                "id": row["id"],
                "show": row["show"],
                "title": row["title"],
                "published_at": row["published_at"],
                "duration_sec": row["duration_sec"],
                "preacher": row["preacher"],
                "participants": json.loads(row["participants_json"] or "[]"),
                "youtube_id": row["youtube_id"],
            }
        )
    return {
        "episodes": episodes,
        "total": total,
        "page": page,
        "pages": pages,
        "limit": limit,
        "show": show,
        "sort": sort,
    }


def record_click(conn: sqlite3.Connection, clicked_at: str, url: str, label: str, source: str, question: str) -> None:
    with _LOCK:
        conn.execute(
            "INSERT INTO link_clicks (clicked_at, url, label, source, question) VALUES (?, ?, ?, ?, ?)",
            (clicked_at, url, label, source, question),
        )
        conn.commit()


SEARCH_LIMITS = {25, 50, 100}


def agent_usage(conn: sqlite3.Connection, window_days: int = 7) -> dict:
    """Counts-only glance for Koda. No questions, answers, or URLs."""
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=window_days)).isoformat()
    searches = conn.execute(
        """
        SELECT
          COUNT(*) AS searches,
          COALESCE(SUM(cost_usd), 0) AS cost_usd
        FROM searches
        WHERE asked_at >= ?
        """,
        (since,),
    ).fetchone()
    clicks = conn.execute(
        "SELECT COUNT(*) AS n FROM link_clicks WHERE clicked_at >= ?",
        (since,),
    ).fetchone()["n"]
    return {
        "as_of": now.isoformat(),
        "window_days": window_days,
        "searches_7d": searches["searches"],
        "clicks_7d": clicks,
        "spend_usd_7d": round(searches["cost_usd"], 6),
    }


def admin_overview(conn: sqlite3.Connection, limit: int = 40, search_page: int = 1, search_limit: int = 50) -> dict:
    if search_limit not in SEARCH_LIMITS or search_page < 1:
        raise ValueError("That is not a list option.")
    totals = conn.execute(
        """
        SELECT
          COUNT(*) AS searches,
          COALESCE(SUM(input_tokens), 0) AS input_tokens,
          COALESCE(SUM(output_tokens), 0) AS output_tokens,
          COALESCE(SUM(cost_usd), 0) AS cost_usd
        FROM searches
        """
    ).fetchone()
    clicks = conn.execute("SELECT COUNT(*) AS n FROM link_clicks").fetchone()["n"]
    dropped = conn.execute(
        "SELECT COUNT(*) AS n FROM searches WHERE drop_reason IS NOT NULL AND drop_reason != ''"
    ).fetchone()["n"]
    search_total = totals["searches"]
    search_pages = math.ceil(search_total / search_limit) if search_total else 0
    recent_searches = [
        _public_search(row)
        for row in conn.execute(
            """
            SELECT id, asked_at, question, show, time_scope, places, answer_mode,
                   input_tokens, output_tokens, cost_usd, drop_reason, sources_json, share_token
            FROM searches ORDER BY id DESC LIMIT ? OFFSET ?
            """,
            (search_limit, (search_page - 1) * search_limit),
        )
    ]
    dropped_summaries = [
        _public_search(row, dropped=True)
        for row in conn.execute(
            """
            SELECT id, asked_at, question, places, drop_reason, sources_json, share_token
            FROM searches
            WHERE drop_reason IS NOT NULL AND drop_reason != ''
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        )
    ]
    recent_clicks = [
        dict(row)
        for row in conn.execute(
            """
            SELECT clicked_at, url, label, source, question
            FROM link_clicks ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        )
    ]
    return {
        "searches": totals["searches"],
        "clicks": clicks,
        "dropped": dropped,
        "input_tokens": totals["input_tokens"],
        "output_tokens": totals["output_tokens"],
        "cost_usd": round(totals["cost_usd"], 6),
        "recent_searches": recent_searches,
        "search_page": search_page,
        "search_pages": search_pages,
        "search_limit": search_limit,
        "dropped_summaries": dropped_summaries,
        "recent_clicks": recent_clicks,
    }


def searches_csv(conn: sqlite3.Connection) -> str:
    """The whole search log, newest first, as CSV text."""
    import csv
    import io

    labels = {"model": "Summary", "dropped": "Dropped"}
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "When",
        "Question",
        "Show",
        "Time",
        "Places",
        "Answer",
        "Input tokens",
        "Output tokens",
        "Cost",
        "Drop reason",
    ])
    rows = conn.execute(
        """
        SELECT asked_at, question, show, time_scope, places, answer_mode,
               input_tokens, output_tokens, cost_usd, drop_reason
        FROM searches ORDER BY id DESC
        """
    )
    for row in rows:
        writer.writerow([
            row["asked_at"],
            row["question"],
            row["show"],
            row["time_scope"],
            row["places"],
            labels.get(row["answer_mode"], "Sources only"),
            "" if row["input_tokens"] is None else row["input_tokens"],
            "" if row["output_tokens"] is None else row["output_tokens"],
            "" if row["cost_usd"] is None else row["cost_usd"],
            row["drop_reason"] or "",
        ])
    return buffer.getvalue()


def clear_searches(conn: sqlite3.Connection) -> int:
    """Delete the search log. Link clicks stay."""
    with _LOCK:
        removed = conn.execute("SELECT COUNT(*) AS n FROM searches").fetchone()["n"]
        conn.execute("DELETE FROM searches")
        conn.commit()
    return removed


def meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    with _LOCK:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        conn.commit()


def upsert_episode(conn: sqlite3.Connection, draft: EpisodeDraft, updated_at: str) -> bool:
    """Insert a new episode. Return True when the row was created."""
    existing = conn.execute("SELECT id, title, description FROM episodes WHERE id = ?", (draft.id,)).fetchone()
    participants = json.dumps(list(draft.participants))
    with _LOCK:
        if existing is None:
            conn.execute(
                """
                INSERT INTO episodes (
                  id, show, title, description, published_at, duration_sec, audio_url,
                  preacher, participants_json, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    draft.id,
                    draft.show,
                    draft.title,
                    draft.description,
                    draft.published_at,
                    draft.duration_sec,
                    draft.audio_url,
                    draft.preacher,
                    participants,
                    updated_at,
                ),
            )
            conn.execute(
                "INSERT INTO episodes_fts(title, episode_id) VALUES (?, ?)",
                (draft.title, draft.id),
            )
            conn.commit()
            return True
        title_changed = existing["title"] != draft.title
        description_changed = existing["description"] != draft.description
        if title_changed or description_changed:
            conn.execute(
                """
                UPDATE episodes
                SET title = ?, description = ?, preacher = ?, participants_json = ?, audio_url = ?, updated_at = ?
                WHERE id = ?
                """,
                (draft.title, draft.description, draft.preacher, participants, draft.audio_url, updated_at, draft.id),
            )
            if title_changed:
                conn.execute("DELETE FROM episodes_fts WHERE episode_id = ?", (draft.id,))
                conn.execute(
                    "INSERT INTO episodes_fts(title, episode_id) VALUES (?, ?)",
                    (draft.title, draft.id),
                )
            conn.commit()
        return False


def speaker_overrides(conn: sqlite3.Connection, episode_id: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT raw_label, display_name FROM speaker_labels WHERE episode_id = ?",
        (episode_id,),
    ).fetchall()
    return {row["raw_label"]: row["display_name"] for row in rows}


def relabel(conn: sqlite3.Connection, episode_id: str, raw_label: str, display_name: str) -> int:
    name = display_name.strip()
    if not name:
        raise ValueError("Speaker name is required")
    with _LOCK:
        conn.execute(
            """
            INSERT INTO speaker_labels(episode_id, raw_label, display_name)
            VALUES (?, ?, ?)
            ON CONFLICT(episode_id, raw_label) DO UPDATE SET display_name = excluded.display_name
            """,
            (episode_id, raw_label, name),
        )
        cursor = conn.execute(
            "UPDATE segments SET speaker = ? WHERE episode_id = ? AND raw_label = ?",
            (name, episode_id, raw_label),
        )
        conn.commit()
        return cursor.rowcount


def replace_segments(conn: sqlite3.Connection, episode_id: str, rows: list[tuple]) -> list[int]:
    """Replace transcript rows. Each tuple is speaker, raw_label, start, end, text."""
    with _LOCK:
        conn.execute("DELETE FROM segments_fts WHERE episode_id = ?", (episode_id,))
        conn.execute("DELETE FROM segments WHERE episode_id = ?", (episode_id,))
        ids = []
        for speaker, raw_label, start, end, text in rows:
            cursor = conn.execute(
                """
                INSERT INTO segments(episode_id, speaker, raw_label, start_sec, end_sec, text)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (episode_id, speaker, raw_label, start, end, text),
            )
            ids.append(int(cursor.lastrowid))
        conn.commit()
        return ids


def write_embeddings(conn: sqlite3.Connection, pairs: list[tuple[int, bytes]]) -> None:
    with _LOCK:
        conn.executemany("UPDATE segments SET embedding = ? WHERE id = ?", [(blob, sid) for sid, blob in pairs])
        conn.commit()


def rebuild_segment_fts(conn: sqlite3.Connection, episode_id: str) -> None:
    rows = conn.execute(
        "SELECT id, text FROM segments WHERE episode_id = ?",
        (episode_id,),
    ).fetchall()
    with _LOCK:
        conn.execute("DELETE FROM segments_fts WHERE episode_id = ?", (episode_id,))
        conn.executemany(
            "INSERT INTO segments_fts(text, segment_id, episode_id) VALUES (?, ?, ?)",
            [(row["text"], str(row["id"]), episode_id) for row in rows],
        )
        conn.commit()


def set_episode_state(conn: sqlite3.Connection, episode_id: str, **fields: object) -> None:
    if not fields:
        return
    assignments = ", ".join(f"{key} = ?" for key in fields)
    with _LOCK:
        conn.execute(
            f"UPDATE episodes SET {assignments} WHERE id = ?",
            (*fields.values(), episode_id),
        )
        conn.commit()
