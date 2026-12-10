"""Choose the message video, not the full worship recording or a short clip."""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from app.textutil import headline, normalize, parse_clock

_STOP = {
    "a", "an", "the", "of", "to", "and", "for", "in", "on", "your", "you",
    "is", "it", "that", "this", "with", "from", "at", "be", "are", "was",
    "how", "what", "why", "when", "who", "into", "about", "just", "not",
}
_MIN_CONTAINMENT = 0.8
_DURATION_SLACK_SEC = 12 * 60
_DURATION_RATIO = 0.25
_FALLBACK_SLACK_SEC = 60
_UPLOAD_WINDOW_DAYS = 1
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class VideoHit:
    video_id: str
    title: str
    owner: str
    duration_sec: int | None
    uploaded_at: datetime | str | None = None


_GUEST_CLAUSE = re.compile(r"\((?:ft|feat)\.?\s+[^)]*\)", re.IGNORECASE)


def comparable_headline(title: str) -> str:
    return _GUEST_CLAUSE.sub(" ", headline(title))


def tokens(text: str) -> set[str]:
    return {token for token in normalize(text).split() if token not in _STOP and len(token) > 2}


def containment(needle: set[str], haystack: set[str]) -> float:
    if not needle:
        return 0.0
    return len(needle & haystack) / len(needle)


def duration_compatible(episode_sec: int, video_sec: int | None) -> bool:
    if video_sec is None:
        return False
    slack = max(_DURATION_SLACK_SEC, _DURATION_RATIO * episode_sec)
    return abs(video_sec - episode_sec) <= slack


def _rejected_title(show: str, title: str) -> bool:
    lowered = normalize(title)
    if "full worship" in lowered:
        return True
    is_live_free = "live free" in lowered
    if show == "live_free":
        return not is_live_free
    return is_live_free


def choose_video(show: str, title: str, duration_sec: int, hits: list[VideoHit]) -> VideoHit | None:
    episode_tokens = tokens(comparable_headline(title))
    best: tuple[float, int, VideoHit] | None = None
    for hit in hits:
        owner = normalize(hit.owner)
        if "lakepointe" not in owner:
            continue
        if _rejected_title(show, hit.title):
            continue
        score = containment(episode_tokens, tokens(comparable_headline(hit.title)))
        if score < _MIN_CONTAINMENT:
            continue
        if not duration_compatible(duration_sec, hit.duration_sec):
            continue
        delta = abs((hit.duration_sec or 0) - duration_sec)
        if best is None or score > best[0] or (score == best[0] and delta < best[1]):
            best = (score, delta, hit)
    return best[2] if best else None


def _nth_sunday(year: int, month: int, n: int) -> int:
    first = datetime(year, month, 1)
    offset = (6 - first.weekday()) % 7
    return 1 + offset + (n - 1) * 7


def _chicago_offset(instant: datetime) -> timedelta:
    """America/Chicago as a UTC offset, including daylight time."""
    utc = instant.astimezone(timezone.utc)
    # 02:00 CST is 08:00 UTC. 02:00 CDT, when the clocks fall back, is 07:00 UTC.
    start = datetime(utc.year, 3, _nth_sunday(utc.year, 3, 2), 8, tzinfo=timezone.utc)
    end = datetime(utc.year, 11, _nth_sunday(utc.year, 11, 1), 7, tzinfo=timezone.utc)
    if start <= utc < end:
        return timedelta(hours=-5)
    return timedelta(hours=-6)


def _aware(value: datetime | str | None) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if _DATE_ONLY.fullmatch(text):
            year, month, day = (int(part) for part in text.split("-"))
            # Noon UTC stays on this calendar date in both CST and CDT.
            return datetime(year, month, day, 12, tzinfo=timezone.utc)
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _chicago_day(value: datetime | str | None) -> date | None:
    parsed = _aware(value)
    if parsed is None:
        return None
    utc = parsed.astimezone(timezone.utc)
    return (utc + _chicago_offset(utc)).date()


def _uploaded_within_window(published_at: datetime | str | None, uploaded_at: datetime | str | None) -> bool:
    published = _chicago_day(published_at)
    uploaded = _chicago_day(uploaded_at)
    if published is None or uploaded is None:
        return False
    return abs((uploaded - published).days) <= _UPLOAD_WINDOW_DAYS


def _shorter_delta(episode_sec: int, video_sec: int | None) -> int | None:
    """How much shorter the video is, when it is a message-length cut."""
    if video_sec is None or video_sec > episode_sec:
        return None
    delta = episode_sec - video_sec
    if delta > _FALLBACK_SLACK_SEC:
        return None
    return delta


def choose_by_duration(
    show: str,
    duration_sec: int,
    hits: list[VideoHit],
    published_at: datetime | str | None = None,
    uploaded_at_for: Callable[[str], datetime | str | None] | None = None,
) -> VideoHit | None:
    """Match a retitled upload by Chicago publish day and a shorter cut.

    Search results do not carry an absolute upload time. Pass uploaded_at on
    the hit, or uploaded_at_for to look one up. The closest length wins.
    """
    best: tuple[int, VideoHit] | None = None
    looked_up: dict[str, datetime | str | None] = {}
    for hit in hits:
        if "lakepointe" not in normalize(hit.owner):
            continue
        if _rejected_title(show, hit.title):
            continue
        delta = _shorter_delta(duration_sec, hit.duration_sec)
        if delta is None:
            continue
        uploaded = hit.uploaded_at
        if uploaded is None and uploaded_at_for is not None:
            if hit.video_id not in looked_up:
                looked_up[hit.video_id] = uploaded_at_for(hit.video_id)
            uploaded = looked_up[hit.video_id]
        if not _uploaded_within_window(published_at, uploaded):
            continue
        if best is None or delta < best[0]:
            best = (delta, hit)
    return best[1] if best else None


def search_queries(show: str, title: str) -> list[str]:
    head = comparable_headline(title)
    suffix = "Live Free Lakepointe" if show == "live_free" else "Lakepointe Church"
    short = " ".join(head.split()[:8])
    queries = [f"{head} {suffix}", f"{short} {suffix}"]
    unique: list[str] = []
    for query in queries:
        cleaned = " ".join(query.split())
        if cleaned and cleaned not in unique:
            unique.append(cleaned)
    return unique


def search_query(show: str, title: str) -> str:
    return search_queries(show, title)[0]


_VIDEO_ID = re.compile(r"^[\w-]{11}$")
_CHAPTER_LINE = re.compile(
    r"^\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*(?:[-–—]\s*|\s+)(.+?)\s*$"
)
_HOUSEKEEPING = re.compile(
    r"(?i)(?:"
    r"^coming up\b|"
    r"^intro(?:duction)?\b|"
    r"^welcome\b|"
    r"^outro\b|"
    r"\bepisode preview\b|"
    r"\bpreview\b|"
    r"\bclosing prayer\b|"
    r"^closing\b|"
    r"join us for church|"
    r"church online|"
    r"\bgiveaway\b|"
    r"baptism weekend|"
    r"podcast goes|"
    r"\bis coming\b|"
    r"\bis back\b|"
    r"\bmobilize\b|"
    r"text\s+[\"'“]?\s*vote"
    r")"
)


def valid_video_id(video_id: str | None) -> bool:
    return bool(video_id and _VIDEO_ID.fullmatch(video_id))


def published_within_days(published_at: str | None, days: int = 7, now: datetime | None = None) -> bool:
    """True when an episode is new enough to feature and to collect chapters for."""
    if not published_at:
        return False
    try:
        published = datetime.fromisoformat(published_at)
    except ValueError:
        return False
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current - published <= timedelta(days=days)


def parse_chapters(description: str | None) -> list[dict]:
    """Timestamped chapter lines from a YouTube description."""
    chapters = []
    for line in (description or "").splitlines():
        match = _CHAPTER_LINE.match(line.strip())
        if not match:
            continue
        start = parse_clock(match.group(1))
        title = match.group(2).strip(" -")
        if start is None or not title:
            continue
        chapters.append({"title": title, "start_sec": start})
    return chapters


def topical_chapters(chapters: list[dict]) -> list[dict]:
    """Drop cold opens, plugs, previews, and closings. Keep the conversation."""
    kept = []
    for chapter in chapters:
        title = str(chapter.get("title") or "").strip()
        if not title or _HOUSEKEEPING.search(title):
            continue
        kept.append({"title": title, "start_sec": int(chapter["start_sec"])})
    return kept


def _player_payload(video_id: str, timeout: int = 30) -> dict | None:
    body = {
        "context": {
            "client": {
                "clientName": "WEB",
                "clientVersion": "2.20250925.01.00",
                "hl": "en",
                "gl": "US",
            }
        },
        "videoId": video_id,
    }
    request = urllib.request.Request(
        "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode())
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def fetch_video_description(video_id: str, timeout: int = 30) -> str | None:
    """Return the description, or None when YouTube could not be read."""
    if not valid_video_id(video_id):
        return None
    payload = _player_payload(video_id, timeout)
    if payload is None:
        return None
    details = payload.get("videoDetails") or {}
    if not details.get("shortDescription") and details.get("videoId") != video_id:
        return None
    return details.get("shortDescription") or ""


def fetch_video_uploaded_at(video_id: str, timeout: int = 30) -> datetime | None:
    """Absolute upload time. Search hits only say things like '4 hours ago'."""
    if not valid_video_id(video_id):
        return None
    payload = _player_payload(video_id, timeout)
    if not payload:
        return None
    micro = (payload.get("microformat") or {}).get("playerMicroformatRenderer") or {}
    external = micro.get("externalVideoId")
    if external and external != video_id:
        return None
    return _aware(micro.get("publishDate") or micro.get("uploadDate"))


def _walk_renderers(node, found: list[VideoHit]) -> None:
    if isinstance(node, dict):
        renderer = node.get("videoRenderer")
        if isinstance(renderer, dict):
            title = "".join(run.get("text", "") for run in renderer.get("title", {}).get("runs", []))
            owner = "".join(run.get("text", "") for run in renderer.get("ownerText", {}).get("runs", []))
            length = (renderer.get("lengthText") or {}).get("simpleText")
            video_id = renderer.get("videoId")
            if video_id and title:
                found.append(
                    VideoHit(
                        video_id=video_id,
                        title=title,
                        owner=owner,
                        duration_sec=parse_clock(length),
                    )
                )
        for value in node.values():
            _walk_renderers(value, found)
    elif isinstance(node, list):
        for value in node:
            _walk_renderers(value, found)


def search_youtube(query: str, timeout: int = 30) -> list[VideoHit]:
    body = {
        "context": {
            "client": {
                "clientName": "WEB",
                "clientVersion": "2.20250925.01.00",
                "hl": "en",
                "gl": "US",
            }
        },
        "query": query,
    }
    request = urllib.request.Request(
        "https://www.youtube.com/youtubei/v1/search?prettyPrint=false",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode())
    found: list[VideoHit] = []
    _walk_renderers(payload, found)
    # YouTube sometimes repeats a video in related shelves.
    unique: list[VideoHit] = []
    seen: set[str] = set()
    for hit in found:
        if hit.video_id in seen:
            continue
        seen.add(hit.video_id)
        unique.append(hit)
    return unique


def looks_like_block(exc: BaseException) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return any(token in text for token in ("429", "403", "blocked", "too many", "unavailable"))
