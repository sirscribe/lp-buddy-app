"""Small text helpers shared by ingest, matching, and citations."""

from __future__ import annotations

import html
import re
from datetime import datetime

_TAG = re.compile(r"\[[^\]]{1,40}\]")
_HTML = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")
_LENGTH = re.compile(r"^\d{1,2}(?::\d{2}){1,2}$")


def plain_text(value: str | None) -> str:
    text = _HTML.sub(" ", value or "")
    text = html.unescape(text).replace("\xa0", " ")
    return _SPACE.sub(" ", text).strip()


_PROMO = re.compile(
    r"(?:\s*💬)?\s*(?:This week[’']s giveaway|Want a Live Free hat)\b.*",
    re.IGNORECASE,
)


def episode_account(description: str | None) -> str:
    """Show notes with the recurring merch and app pitch removed."""
    return _PROMO.sub("", plain_text(description)).strip()


_LI = re.compile(r"<li\b[^>]*>(.*?)</li>", re.IGNORECASE | re.DOTALL)


def episode_topics(description: str | None) -> list[str]:
    """Bullet lines from the episode's show notes. Prose and promo stay out."""
    topics = []
    for match in _LI.finditer(description or ""):
        text = plain_text(match.group(1))
        if not text or _PROMO.search(text):
            continue
        topics.append(text)
    return topics


def normalize(text: str) -> str:
    text = html.unescape(text or "")
    for src, dest in (
        ("\u2019", "'"),
        ("\u2018", "'"),
        ("\u201c", '"'),
        ("\u201d", '"'),
        ("\u2013", " "),
        ("\u2014", " "),
    ):
        text = text.replace(src, dest)
    text = text.lower()
    text = re.sub(r"[^a-z0-9'\s]+", " ", text)
    return _SPACE.sub(" ", text).strip()


def headline(title: str) -> str:
    return (title or "").split("|", 1)[0].strip()


def clean_caption(text: str) -> str:
    text = _TAG.sub(" ", text or "")
    return _SPACE.sub(" ", text).strip()


def parse_clock(value: str | None) -> int | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    if not _LENGTH.fullmatch(value):
        return None
    seconds = 0
    for part in value.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds


def format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def youtube_url(video_id: str, start_sec: float) -> str:
    start = max(0, int(start_sec))
    return f"https://www.youtube.com/watch?v={video_id}&t={start}s"


def isoformat(value: datetime) -> str:
    return value.isoformat()
