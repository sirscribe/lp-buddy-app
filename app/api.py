"""Local chat page and /ask API."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from app.access import (
    admin_cookie_matches,
    codes_match,
    cookie_matches,
    grant_access,
    grant_admin,
    require_access,
    require_admin,
    require_agent,
    require_partner,
)
from app.answer import answer_question, resolve_saved_sources
from app.config import get_settings, resolve_activity_path
from app.db import (
    admin_overview,
    agent_usage,
    connect,
    connect_activity,
    clear_searches,
    list_catalog,
    meta_get,
    migrate_activity,
    ensure_share_token,
    get_search,
    get_search_by_token,
    record_click,
    record_search,
    searches_csv,
    relabel,
    set_episode_state,
)
from app.embeddings import build_embedder
from app.pipeline import Scheduler, run_sync
from app.retrieve import VectorIndex, catalog_years, resolve_scope
from app.textutil import format_timestamp, youtube_url
from app.youtube import fetch_video_description, parse_chapters, topical_chapters

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "static" / "index.html"


class AskBody(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    show: str = "all"
    time: str = "all"
    offset: int = Field(default=0, ge=0, le=5000)


class RelabelBody(BaseModel):
    raw_label: str = Field(min_length=1, max_length=80)
    display_name: str = Field(min_length=1, max_length=120)


class AccessBody(BaseModel):
    code: str = Field(min_length=1, max_length=200)


class AdminBody(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class ClickBody(BaseModel):
    url: str = Field(min_length=8, max_length=500)
    label: str = Field(default="", max_length=120)
    source: str = Field(default="source", max_length=20)
    question: str = Field(default="", max_length=500)


def _embedder(settings):
    provider = "openai" if settings.embed_provider == "openai" else "local"
    return build_embedder(provider, settings.model_cache, settings.openai_api_key)


def catalog_status(conn) -> dict:
    row = conn.execute(
        """
        SELECT
          COUNT(*) AS episodes,
          COALESCE(SUM(status = 'indexed'), 0) AS indexed,
          COALESCE(SUM(show = 'sermon' AND status = 'indexed'), 0) AS sermons,
          COALESCE(SUM(show = 'sermon'), 0) AS sermons_total,
          COALESCE(SUM(show = 'live_free' AND status = 'indexed'), 0) AS live_free,
          COALESCE(SUM(show = 'live_free'), 0) AS live_free_total,
          COALESCE(SUM(status = 'error'), 0) AS errors,
          COALESCE(SUM(status = 'unmatched'), 0) AS unmatched
        FROM episodes
        """
    ).fetchone()
    running = (meta_get(conn, "sync_running") or "0") not in {"0", ""}
    return {
        "episodes": row["episodes"],
        "indexed": row["indexed"],
        "sermons": row["sermons"],
        "sermons_total": row["sermons_total"],
        "live_free": row["live_free"],
        "live_free_total": row["live_free_total"],
        "errors": row["errors"],
        "unmatched": row["unmatched"],
        "syncing": running,
        "last_sync_at": meta_get(conn, "last_sync_at"),
        "message": meta_get(conn, "sync_message") or "",
        "transcript_provider": get_settings().transcribe_provider,
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.settings = settings
    app.state.conn = connect(settings.database_path)
    app.state.activity = connect_activity(resolve_activity_path(settings))
    migrate_activity(app.state.conn, app.state.activity)
    app.state.index = VectorIndex()
    app.state.embedder = None
    app.state.partner_hits = []
    app.state.scheduler = Scheduler(settings)
    if os.environ.get("LP_SCHEDULER", "1") != "0":
        app.state.scheduler.start()
    yield
    app.state.scheduler.stop_scheduler()
    app.state.activity.close()
    app.state.conn.close()


app = FastAPI(title="LP Buddy", lifespan=lifespan)


def public_origin(request: Request) -> str:
    configured = (os.environ.get("PUBLIC_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost"
    return f"{proto}://{host}"


def asset(name: str, media_type: str):
    path = ROOT / "static" / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Missing file")
    return FileResponse(path, media_type=media_type)


def _index(request: Request) -> HTMLResponse:
    html = INDEX.read_text(encoding="utf-8").replace("__ORIGIN__", public_origin(request))
    return HTMLResponse(html)


@app.get("/")
def home(request: Request):
    return _index(request)


_LEGACY_ANSWER = re.compile(r"^[1-9]\d*$")


@app.get("/a/{answer_key}")
def shared_page(answer_key: str, request: Request):
    if _LEGACY_ANSWER.fullmatch(answer_key):
        return _index(request)
    if get_search_by_token(app.state.activity, answer_key) is None:
        raise HTTPException(status_code=404, detail="That shared answer is not available.")
    return _index(request)


@app.get("/admin")
def admin_page():
    return FileResponse(ROOT / "static" / "admin.html")


@app.get("/browse")
def browse_page():
    return FileResponse(ROOT / "static" / "browse.html")


@app.get("/t/{episode_id}")
def transcript_page(episode_id: str):
    return FileResponse(ROOT / "static" / "transcript.html")


@app.get("/manifest.webmanifest")
def manifest():
    return asset("manifest.webmanifest", "application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return asset("sw.js", "application/javascript")


@app.get("/icon-192.png")
def icon_192():
    return asset("icon-192.png", "image/png")


@app.get("/icon-512.png")
def icon_512():
    return asset("icon-512.png", "image/png")


@app.get("/apple-touch-icon.png")
def apple_icon():
    return asset("apple-touch-icon.png", "image/png")


@app.get("/og.png")
def share_image():
    return asset("og.png", "image/png")


@app.get("/api/session")
def session(request: Request):
    code = app.state.settings.access_code
    return {"required": bool(code), "ok": cookie_matches(request, code)}


@app.post("/api/session")
def open_session(body: AccessBody, request: Request, response: Response):
    code = app.state.settings.access_code
    if not code:
        return {"required": False, "ok": True}
    if not codes_match(body.code, code):
        raise HTTPException(status_code=401, detail="That access code is not right.")
    grant_access(response, request, code)
    return {"required": True, "ok": True}


@app.get("/api/status", dependencies=[Depends(require_access)])
def status():
    return catalog_status(app.state.conn)


def _chapter_payload(conn, row) -> list[dict]:
    raw = row["chapters_json"]
    video_id = row["youtube_id"] or None
    if raw is None and video_id:
        description = fetch_video_description(video_id)
        if description is not None:
            raw = json.dumps(parse_chapters(description))
            set_episode_state(conn, row["id"], chapters_json=raw)
    try:
        stored = json.loads(raw) if raw else []
    except json.JSONDecodeError:
        stored = []
    chapters = []
    for chapter in topical_chapters(stored):
        start = int(chapter["start_sec"])
        chapters.append(
            {
                "title": chapter["title"],
                "start_sec": start,
                "timestamp": format_timestamp(start),
                "youtube_url": youtube_url(video_id, start) if video_id else None,
            }
        )
    return chapters


def _transcript_segments(conn, episode_id: str, video_id: str | None) -> list[dict]:
    rows = conn.execute(
        """
        SELECT speaker, start_sec, end_sec, text
        FROM segments
        WHERE episode_id = ?
        ORDER BY start_sec, id
        """,
        (episode_id,),
    ).fetchall()
    segments = []
    for row in rows:
        start = float(row["start_sec"])
        segments.append(
            {
                "speaker": row["speaker"],
                "start_sec": start,
                "end_sec": float(row["end_sec"]),
                "timestamp": format_timestamp(start),
                "youtube_url": youtube_url(video_id, start) if video_id else None,
                "text": row["text"],
            }
        )
    return segments


def _transcript_text(episode: dict) -> str:
    show = "Live Free" if episode["show"] == "live_free" else "Sermon"
    when = (episode["published_at"] or "")[:10]
    lines = [f"# {episode['title']}", f"# {show} · {when}"]
    if episode.get("youtube_url"):
        lines.append(f"# {episode['youtube_url']}")
    lines.append("")
    for segment in episode["segments"]:
        speaker = f"{segment['speaker']}: " if segment.get("speaker") else ""
        lines.append(f"[{segment['timestamp']}] {speaker}{segment['text']}")
    return "\n".join(lines) + "\n"


def _transcript_response(episode_id: str, layout: str):
    if layout not in {"json", "text"}:
        raise HTTPException(status_code=400, detail="That is not a transcript format.")
    row = app.state.conn.execute(
        """
        SELECT id, show, title, description, published_at, duration_sec,
               preacher, participants_json, youtube_id, chapters_json
        FROM episodes
        WHERE id = ?
        """,
        (episode_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Episode not found")
    segments = _transcript_segments(app.state.conn, episode_id, row["youtube_id"] or None)
    if not segments:
        raise HTTPException(status_code=404, detail="That transcript is not available.")
    episode = _episode_payload(app.state.conn, row)
    episode.pop("youtube_id", None)
    episode["segments"] = segments
    if layout == "text":
        return Response(content=_transcript_text(episode), media_type="text/plain; charset=utf-8")
    return episode


def _episode_payload(conn, row) -> dict:
    video_id = row["youtube_id"] or None
    return {
        "id": row["id"],
        "show": row["show"],
        "title": row["title"],
        "published_at": row["published_at"],
        "duration_sec": row["duration_sec"],
        "preacher": row["preacher"],
        "participants": json.loads(row["participants_json"] or "[]"),
        "chapters": _chapter_payload(conn, row),
        "youtube_id": video_id,
        "youtube_url": f"https://www.youtube.com/watch?v={video_id}" if video_id else None,
    }


@app.get("/api/catalog", dependencies=[Depends(require_access)])
def catalog(
    show: str = "all",
    sort: str = "newest",
    page: int = Query(default=1, ge=1, le=10000),
    limit: int = 50,
):
    try:
        result = list_catalog(app.state.conn, show, sort, page, limit)
    except ValueError:
        raise HTTPException(status_code=400, detail="That is not a catalog option.")
    for episode in result["episodes"]:
        video_id = episode.pop("youtube_id", None)
        episode["youtube_url"] = f"https://www.youtube.com/watch?v={video_id}" if video_id else None
    return result


@app.get("/api/recent", dependencies=[Depends(require_access)])
def recent():
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    rows = app.state.conn.execute(
        """
        SELECT id, show, title, description, published_at, duration_sec,
               preacher, participants_json, youtube_id, chapters_json
        FROM episodes
        WHERE published_at >= ?
        ORDER BY published_at DESC
        """,
        (cutoff,),
    ).fetchall()
    return {"episodes": [_episode_payload(app.state.conn, row) for row in rows]}


@app.post("/api/ask", dependencies=[Depends(require_access)])
def ask(body: AskBody):
    conn = app.state.conn
    indexed = conn.execute("SELECT COUNT(*) AS n FROM segments").fetchone()["n"]
    if indexed == 0:
        raise HTTPException(status_code=409, detail="The archive is still being indexed.")
    if app.state.embedder is None:
        app.state.embedder = _embedder(app.state.settings)
    try:
        scope = resolve_scope(body.show, body.time)
    except ValueError:
        raise HTTPException(status_code=400, detail="That show or time is not a search option.")
    result = answer_question(
        conn,
        body.question,
        app.state.embedder,
        app.state.index,
        app.state.settings,
        scope=scope,
        offset=body.offset,
    )
    result["show"] = body.show
    result["time"] = body.time
    usage = result.pop("usage", None) or {}
    if body.offset == 0:
        sources = [
            {
                "segment_id": item.get("segment_id"),
                "episode_id": item.get("episode_id"),
                "timestamp": item.get("timestamp") or "",
            }
            for item in result.get("citations") or []
            if item.get("segment_id") is not None and item.get("episode_id")
        ]
        try:
            search_id = record_search(
                app.state.activity,
                datetime.now(timezone.utc).isoformat(),
                body.question,
                body.show,
                body.time,
                int(result.get("places") or 0),
                result.get("answer_mode") or "extractive",
                usage.get("input_tokens"),
                usage.get("output_tokens"),
                usage.get("cost_usd"),
                result.get("drop_reason"),
                result.get("answer") or "",
                sources,
            )
            result["search_id"] = search_id
        except Exception:
            logging.getLogger("lp").exception("Could not record the search")
    return result


def _saved_answer_payload(row, *, include_search_id: bool) -> dict:
    try:
        sources = json.loads(row["sources_json"])
    except json.JSONDecodeError:
        raise HTTPException(status_code=404, detail="That shared answer is not available.")
    citations = resolve_saved_sources(app.state.conn, sources)
    years = catalog_years(app.state.conn)
    dropped = row["answer_mode"] == "dropped"
    payload = {
        "question": row["question"],
        "answer": row["answer"] or "",
        "answer_mode": row["answer_mode"],
        "summary_note": "No summary available for this search." if dropped else "",
        "citations": [citation.as_dict() for citation in citations],
        "places": row["places"],
        "has_more": False,
        "years": years,
        "from_year": years[0] if years else None,
        "show": row["show"],
        "time": row["time_scope"],
    }
    if row["share_token"]:
        payload["share_path"] = f"/a/{row['share_token']}"
    if include_search_id:
        payload["search_id"] = row["id"]
    return payload


@app.get("/api/answers/{answer_key}")
def shared_answer(answer_key: str, request: Request):
    if answer_key.isdigit():
        require_access(request)
        row = get_search(app.state.activity, int(answer_key))
        include_search_id = True
    else:
        row = get_search_by_token(app.state.activity, answer_key)
        include_search_id = False
    if row is None or row["sources_json"] is None:
        raise HTTPException(status_code=404, detail="That shared answer is not available.")
    return _saved_answer_payload(row, include_search_id=include_search_id)


@app.post("/api/answers/{search_id}/share", dependencies=[Depends(require_access)])
def publish_share(search_id: int):
    token = ensure_share_token(app.state.activity, search_id)
    if not token:
        raise HTTPException(status_code=404, detail="That shared answer is not available.")
    return {"share_path": f"/a/{token}"}


@app.post("/api/clicks", dependencies=[Depends(require_access)])
def track_click(body: ClickBody):
    if body.source not in {"summary", "source"}:
        raise HTTPException(status_code=400, detail="That click is not a tracked link.")
    if "youtube.com" not in body.url and "youtu.be" not in body.url:
        raise HTTPException(status_code=400, detail="That click is not a tracked link.")
    record_click(
        app.state.activity,
        datetime.now(timezone.utc).isoformat(),
        body.url,
        body.label.strip(),
        body.source,
        body.question.strip(),
    )
    return {"ok": True}


@app.get("/api/admin/session")
def admin_session(request: Request):
    password = app.state.settings.admin_password
    return {"required": bool(password), "ok": admin_cookie_matches(request, password)}


@app.post("/api/admin/session")
def open_admin(body: AdminBody, request: Request, response: Response):
    password = app.state.settings.admin_password
    if not password:
        raise HTTPException(status_code=404, detail="Admin is not configured.")
    if not codes_match(body.password, password):
        raise HTTPException(status_code=401, detail="That password is not right.")
    grant_admin(response, request, password)
    return {"ok": True}


@app.get("/api/admin/searches.csv", dependencies=[Depends(require_admin)])
def export_searches():
    body = "\ufeff" + searches_csv(app.state.activity)
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="lp-buddy-searches.csv"'},
    )


@app.post("/api/admin/searches/clear", dependencies=[Depends(require_admin)])
def clear_search_list():
    return {"removed": clear_searches(app.state.activity)}


@app.get("/api/admin/overview", dependencies=[Depends(require_admin)])
def overview(page: int = Query(default=1, ge=1, le=10000), limit: int = 50):
    try:
        return admin_overview(app.state.activity, search_page=page, search_limit=limit)
    except ValueError:
        raise HTTPException(status_code=400, detail="That is not a list option.")


def _run_manual_sync() -> None:
    try:
        run_sync(app.state.settings)
    finally:
        app.state.index = VectorIndex()


@app.get("/api/admin/sync", dependencies=[Depends(require_admin)])
def admin_sync_status():
    return catalog_status(app.state.conn)


@app.post("/api/admin/sync", dependencies=[Depends(require_admin)])
def admin_sync_now():
    if catalog_status(app.state.conn)["syncing"]:
        return {"started": False, "reason": "A check is already running."}
    threading.Thread(target=_run_manual_sync, name="lp-manual-sync", daemon=True).start()
    return {"started": True}


def _agent_episode(episode: dict) -> dict:
    episode["transcript_url"] = f"/api/agent/episodes/{episode['id']}/transcript"
    return episode


@app.get("/api/agent/usage", dependencies=[Depends(require_agent)])
def agent_usage_glance():
    """Rolling 7-day usage counts for Koda. No question text or URLs."""
    return agent_usage(app.state.activity)


@app.get("/api/agent/recent", dependencies=[Depends(require_agent)])
def agent_recent():
    result = recent()
    result["episodes"] = [_agent_episode(episode) for episode in result["episodes"]]
    return result


@app.get("/api/agent/catalog", dependencies=[Depends(require_agent)])
def agent_catalog(
    show: str = "all",
    sort: str = "newest",
    page: int = Query(default=1, ge=1, le=10000),
    limit: int = 50,
):
    return catalog(show, sort, page, limit)


@app.get("/api/agent/episodes/{episode_id}", dependencies=[Depends(require_agent)])
def agent_episode(episode_id: str):
    row = app.state.conn.execute(
        """
        SELECT id, show, title, description, published_at, duration_sec,
               preacher, participants_json, youtube_id, chapters_json
        FROM episodes
        WHERE id = ?
        """,
        (episode_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Episode not found")
    return _agent_episode(_episode_payload(app.state.conn, row))


@app.get("/api/episodes/{episode_id}/transcript", dependencies=[Depends(require_access)])
def episode_transcript(episode_id: str, format: str = "json"):
    return _transcript_response(episode_id, format)


@app.get("/api/agent/episodes/{episode_id}/transcript", dependencies=[Depends(require_agent)])
def agent_transcript(episode_id: str, format: str = "json"):
    return _transcript_response(episode_id, format)


@app.post("/api/partner/ask", dependencies=[Depends(require_partner)])
def partner_ask(body: AskBody):
    return ask(body)


@app.post("/api/sync", dependencies=[Depends(require_admin)])
def sync_now():
    summary = run_sync(app.state.settings)
    app.state.index = VectorIndex()
    return summary


@app.post("/api/episodes/{episode_id}/speakers", dependencies=[Depends(require_access)])
def fix_speaker(episode_id: str, body: RelabelBody):
    episode = app.state.conn.execute("SELECT id FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    if episode is None:
        raise HTTPException(status_code=404, detail="Episode not found")
    updated = relabel(app.state.conn, episode_id, body.raw_label, body.display_name)
    return {"updated_segments": updated, "speaker": body.display_name}
