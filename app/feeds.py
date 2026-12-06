"""Parse Lakepointe sermon and Live Free RSS feeds."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from app.config import DEFAULT_HOSTS
from app.speakers import live_free_participants, sermon_speaker
from app.textutil import parse_clock, plain_text


@dataclass(frozen=True)
class EpisodeDraft:
    id: str
    show: str
    title: str
    description: str
    published_at: str
    duration_sec: int
    audio_url: str
    preacher: str | None
    participants: tuple[str, ...]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(item: ET.Element, name: str) -> str:
    for child in item:
        if _local(child.tag) == name and child.text:
            return child.text.strip()
    return ""


def _duration(item: ET.Element) -> int | None:
    for child in item:
        if _local(child.tag) == "duration" and child.text:
            return parse_clock(child.text.strip())
    return None


def _enclosure(item: ET.Element) -> str:
    for child in item:
        if _local(child.tag) == "enclosure":
            return (child.attrib.get("url") or "").strip()
    return ""


def _markup(element: ET.Element) -> str:
    parts = [element.text or ""]
    for child in element:
        parts.append(ET.tostring(child, encoding="unicode"))
        parts.append(child.tail or "")
    return "".join(parts).strip()


def _description(item: ET.Element) -> str:
    """Keep the show-note HTML so topic bullets survive ingest."""
    encoded = ""
    summary = ""
    for child in item:
        name = _local(child.tag)
        markup = _markup(child)
        if name == "encoded" and markup:
            encoded = markup
        elif name in {"description", "summary"} and markup and not summary:
            summary = markup
    return encoded or summary


def parse_feed(xml_text: str, show: str, since: datetime, min_duration_sec: int) -> list[EpisodeDraft]:
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    root = ET.fromstring(xml_text)
    channel = next((el for el in root if _local(el.tag) == "channel"), None)
    if channel is None:
        return []
    drafts: list[EpisodeDraft] = []
    for item in channel:
        if _local(item.tag) != "item":
            continue
        title = plain_text(_child_text(item, "title"))
        guid = _child_text(item, "guid")
        audio = _enclosure(item)
        duration = _duration(item)
        published_raw = _child_text(item, "pubDate")
        if not guid or not title or not audio or duration is None or not published_raw:
            continue
        if duration < min_duration_sec:
            continue
        published = parsedate_to_datetime(published_raw)
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        if published < since:
            continue
        description = _description(item)
        if show == "sermon":
            preacher = sermon_speaker(title)
            participants = (preacher,) if preacher else ()
        else:
            preacher = None
            participants = tuple(live_free_participants(title, plain_text(description), DEFAULT_HOSTS))
        drafts.append(
            EpisodeDraft(
                id=guid,
                show=show,
                title=title,
                description=description,
                published_at=published.isoformat(),
                duration_sec=duration,
                audio_url=audio,
                preacher=preacher,
                participants=participants,
            )
        )
    return drafts
