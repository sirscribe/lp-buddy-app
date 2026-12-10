"""Ingest feeds, match YouTube videos, transcribe, and index new episodes only."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone

import numpy as np

from app.chunking import chunk_utterances
from app.config import LIVE_FREE_FEED, SERMON_FEED, Settings, get_settings
from app.db import (
    connect,
    meta_get,
    meta_set,
    rebuild_segment_fts,
    replace_segments,
    set_episode_state,
    speaker_overrides,
    upsert_episode,
    write_embeddings,
)
from app.embeddings import build_embedder
from app.feeds import EpisodeDraft, parse_feed
from app.speakers import apply_speakers
from app.transcribe import TranscriptBlocked, fetch_transcript
from app.youtube import (
    choose_by_duration,
    choose_video,
    fetch_video_description,
    fetch_video_uploaded_at,
    looks_like_block,
    parse_chapters,
    search_queries,
    search_youtube,
    valid_video_id,
    published_within_days,
)

log = logging.getLogger("lp")

_SYNC = threading.Lock()


def sync_is_due(last_sync_iso: str | None, interval_hours: int, now: datetime) -> bool:
    if not last_sync_iso:
        return True
    last = datetime.fromisoformat(last_sync_iso)
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now - last >= timedelta(hours=interval_hours)


def _fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "LP-Buddy/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8", errors="replace")


def load_drafts(settings: Settings) -> list[EpisodeDraft]:
    drafts: list[EpisodeDraft] = []
    for show, url in (("sermon", SERMON_FEED), ("live_free", LIVE_FREE_FEED)):
        drafts.extend(parse_feed(_fetch(url), show, settings.since, settings.min_duration_sec))
    return drafts


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _participants(episode: sqlite3.Row) -> list[str]:
    import json

    return json.loads(episode["participants_json"] or "[]")


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _lock_fresh(raw: str | None, max_age: int = 900) -> bool:
    if not raw:
        return False
    try:
        heartbeat = datetime.fromisoformat(raw)
    except ValueError:
        return False
    if heartbeat.tzinfo is None:
        heartbeat = heartbeat.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - heartbeat < timedelta(seconds=max_age)


def _store_chapters(conn: sqlite3.Connection, episode: sqlite3.Row) -> None:
    """Save YouTube chapter timestamps for a Live Free episode. Failures wait for a later try."""
    if episode["show"] != "live_free" or not valid_video_id(episode["youtube_id"]):
        return
    if not published_within_days(episode["published_at"]):
        return
    if episode["chapters_json"] is not None:
        return
    description = fetch_video_description(episode["youtube_id"])
    if description is None:
        return
    set_episode_state(conn, episode["id"], chapters_json=json.dumps(parse_chapters(description)))


def process_episode(conn: sqlite3.Connection, episode: sqlite3.Row, settings: Settings, search, transcribe, embedder, upgrade: bool = False, match_only: bool = False) -> str:
    episode_id = episode["id"]
    now = _stamp()
    if not episode["youtube_id"]:
        chosen = None
        for query in search_queries(episode["show"], episode["title"]):
            hits = search(query)
            duration = int(episode["duration_sec"])
            chosen = choose_video(episode["show"], episode["title"], duration, hits)
            if chosen is None:
                chosen = choose_by_duration(
                    episode["show"],
                    duration,
                    hits,
                    episode["published_at"],
                    fetch_video_uploaded_at,
                )
            if chosen is not None:
                break
        if chosen is None:
            set_episode_state(conn, episode_id, status="unmatched", error="No matching YouTube video", updated_at=now)
            if settings.transcribe_provider == "youtube_captions":
                return "unmatched"
        else:
            set_episode_state(
                conn,
                episode_id,
                youtube_id=chosen.video_id,
                youtube_title=chosen.title,
                youtube_duration_sec=chosen.duration_sec,
                status="matched",
                error=None,
                updated_at=now,
            )
        episode = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()

    _store_chapters(conn, episode)

    if match_only:
        return "matched" if episode["youtube_id"] else "unmatched"

    segment_count = conn.execute(
        "SELECT COUNT(*) AS n FROM segments WHERE episode_id = ?",
        (episode_id,),
    ).fetchone()["n"]
    source = episode["transcript_source"]
    needs_transcript = segment_count == 0 or (upgrade and source != settings.transcribe_provider)
    if needs_transcript:
        provider, utterances = transcribe(episode, settings)
        labeled = apply_speakers(
            utterances,
            episode["show"],
            episode["preacher"],
            _participants(episode),
            speaker_overrides(conn, episode_id),
        )
        chunks = chunk_utterances(labeled)
        if not chunks:
            set_episode_state(conn, episode_id, status="error", error="Empty transcript", transcript_source=provider, updated_at=now)
            return "error"
        replace_segments(
            conn,
            episode_id,
            [(chunk.speaker, chunk.raw_label, chunk.start, chunk.end, chunk.text) for chunk in chunks],
        )
        set_episode_state(conn, episode_id, transcript_source=provider, status="transcribed", error=None, updated_at=now)

    missing = conn.execute(
        "SELECT id, text FROM segments WHERE episode_id = ? AND embedding IS NULL ORDER BY id",
        (episode_id,),
    ).fetchall()
    if missing:
        vectors = embedder.embed_passages([row["text"] for row in missing])
        blobs = [(int(row["id"]), np.asarray(vector, dtype=np.float32).tobytes()) for row, vector in zip(missing, vectors)]
        write_embeddings(conn, blobs)
    rebuild_segment_fts(conn, episode_id)
    set_episode_state(conn, episode_id, status="indexed", error=None, updated_at=_stamp())
    return "indexed"


def sync_catalog(conn: sqlite3.Connection, drafts: list[EpisodeDraft], settings: Settings, search, transcribe, embedder, limit: int | None = None, upgrade: bool = False, match_only: bool = False, show: str | None = None) -> dict:
    now = _stamp()
    created = 0
    for draft in drafts:
        if upsert_episode(conn, draft, now):
            created += 1
    rows = conn.execute(
        """
        SELECT * FROM episodes
        WHERE (status != 'indexed' OR (? = 1 AND IFNULL(transcript_source, '') != ?))
          AND (? = '' OR show = ?)
        ORDER BY published_at DESC
        """,
        (1 if upgrade else 0, settings.transcribe_provider, show or "", show or ""),
    ).fetchall()
    if limit is not None:
        rows = rows[:limit]
    done = 0
    failed = 0
    for index, episode in enumerate(rows, start=1):
        meta_set(conn, "sync_heartbeat", _stamp())
        meta_set(conn, "sync_message", f"Indexing {index}/{len(rows)}: {episode['title'][:80]}")
        log.info("Indexing %s/%s %s", index, len(rows), episode["title"])
        stop_beat = threading.Event()

        def _keep_alive(event: threading.Event = stop_beat) -> None:
            while not event.wait(60):
                meta_set(conn, "sync_heartbeat", _stamp())

        beater = threading.Thread(target=_keep_alive, name="lp-heartbeat", daemon=True)
        beater.start()
        try:
            status = process_episode(
                conn, episode, settings, search, transcribe, embedder, upgrade=upgrade, match_only=match_only
            )
            if status == "indexed":
                done += 1
            elif status == "matched" and match_only:
                done += 1
            else:
                failed += 1
                log.warning("Did not index %s (%s)", episode["title"], status)
        except TranscriptBlocked:
            log.error("YouTube blocked caption downloads. Stopping so this sync can resume later.")
            current = conn.execute(
                "SELECT youtube_id FROM episodes WHERE id = ?",
                (episode["id"],),
            ).fetchone()
            if current and current["youtube_id"]:
                set_episode_state(
                    conn,
                    episode["id"],
                    status="matched",
                    error="YouTube blocked captions; will retry",
                    updated_at=_stamp(),
                )
            failed += 1
            break
        except Exception as exc:
            failed += 1
            log.exception("Failed %s", episode["id"])
            retry = " Retrying later." if looks_like_block(exc) else ""
            set_episode_state(
                conn,
                episode["id"],
                status="error",
                error=f"{type(exc).__name__}: {exc}{retry}",
                updated_at=_stamp(),
            )
            if looks_like_block(exc):
                time.sleep(20)
        finally:
            stop_beat.set()
    return {"created": created, "processed": done, "failed": failed, "queued": len(rows)}


def _acquire_db_lock(conn: sqlite3.Connection) -> bool:
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'sync_running'").fetchone()
        beat = conn.execute("SELECT value FROM meta WHERE key = 'sync_heartbeat'").fetchone()
        running = row["value"] if row else "0"
        try:
            pid = int(running)
        except ValueError:
            pid = 0
        if pid and _lock_fresh(beat["value"] if beat else None) and _process_alive(pid):
            conn.execute("ROLLBACK")
            return False
        conn.execute(
            """
            INSERT INTO meta(key, value) VALUES ('sync_running', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(os.getpid()),),
        )
        conn.execute("COMMIT")
        return True
    except Exception:
        conn.execute("ROLLBACK")
        raise


def run_sync(settings: Settings | None = None, limit: int | None = None, upgrade: bool = False, match_only: bool = False, show: str | None = None) -> dict:
    if not _SYNC.acquire(blocking=False):
        return {"skipped": True, "reason": "sync already running"}
    conn = None
    owned = False
    try:
        settings = settings or get_settings()
        conn = connect(settings.database_path)
        if not _acquire_db_lock(conn):
            return {"skipped": True, "reason": "sync already running"}
        owned = True
        with conn:
            conn.execute(
                """
                UPDATE episodes
                SET status = 'matched', error = NULL
                WHERE status = 'error'
                  AND youtube_id IS NOT NULL
                  AND error LIKE '%IpBlocked%'
                """
            )
        meta_set(conn, "sync_heartbeat", _stamp())
        meta_set(conn, "sync_message", "Fetching podcast feeds")
        drafts = load_drafts(settings)
        provider = "openai" if settings.embed_provider == "openai" else "local"
        embedder = build_embedder(provider, settings.model_cache, settings.openai_api_key)
        meta_set(conn, "embed_model", embedder.name)

        def search(query: str):
            last_error: Exception | None = None
            for attempt in range(4):
                time.sleep(0.35 if attempt == 0 else 4 * attempt)
                try:
                    return search_youtube(query)
                except Exception as exc:
                    last_error = exc
                    if attempt == 3:
                        raise
            raise last_error or RuntimeError("YouTube search failed")

        def transcribe(episode, current):
            time.sleep(0.2)
            return fetch_transcript(dict(episode), current)

        summary = sync_catalog(
            conn, drafts, settings, search, transcribe, embedder, limit=limit, upgrade=upgrade, match_only=match_only, show=show
        )
        meta_set(conn, "last_sync_at", _stamp())
        meta_set(
            conn,
            "sync_message",
            f"Indexed {summary['processed']} episodes, {summary['failed']} failed, {summary['created']} new",
        )
        log.info("Sync finished: %s", summary)
        return summary
    finally:
        if conn is not None and owned:
            meta_set(conn, "sync_running", "0")
        if conn is not None:
            conn.close()
        _SYNC.release()


class Scheduler:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._loop, name="lp-sync", daemon=True)
        self.thread.start()

    def stop_scheduler(self) -> None:
        self.stop.set()

    def _loop(self) -> None:
        while not self.stop.is_set():
            try:
                conn = connect(self.settings.database_path)
                last = meta_get(conn, "last_sync_at")
                conn.close()
                if sync_is_due(last, self.settings.sync_interval_hours, datetime.now(timezone.utc)):
                    run_sync(self.settings)
            except Exception:
                log.exception("Scheduled sync failed")
            self.stop.wait(15 * 60)
