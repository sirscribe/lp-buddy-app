"""Speaker names from titles, and diarization-label mapping."""

from __future__ import annotations

import re
from dataclasses import dataclass

_GUEST = re.compile(
    r"\(\s*(?:ft|feat)\.?\s+([^)]+?)\s*\)|\b(?:ft|feat)\.?\s+([A-Z][^|()\n]{2,80}?)(?=\s*[|(]|$)",
    re.IGNORECASE,
)
_TITLE_PREFIX = re.compile(r"^(pastors?|dr|rev|mr|mrs|ms)\.?\s+", re.IGNORECASE)
_NAME = re.compile(r"^[A-Z][\w.'’-]+(?:\s+(?:&|and)\s+[A-Z][\w.'’-]+|\s+[A-Z][\w.'’-]+){0,5}$")


@dataclass(frozen=True)
class Utterance:
    start: float
    end: float
    text: str
    raw_label: str | None = None
    speaker: str | None = None


def _strip_honorific(name: str) -> str:
    cleaned = name.strip(" .")
    previous = None
    while cleaned and cleaned != previous:
        previous = cleaned
        cleaned = _TITLE_PREFIX.sub("", cleaned).strip()
    return cleaned


def sermon_speaker(title: str) -> str | None:
    parts = [part.strip() for part in (title or "").split("|") if part.strip()]
    if len(parts) < 2:
        return None
    candidate = _strip_honorific(parts[-1])
    if not candidate or "live free" in candidate.lower():
        return None
    if _NAME.fullmatch(candidate):
        return candidate
    return None


def extract_guests(title: str) -> list[str]:
    guests: list[str] = []
    for match in _GUEST.finditer(title or ""):
        raw = match.group(1) or match.group(2) or ""
        name = _strip_honorific(raw.strip(" ."))
        if name and name not in guests:
            guests.append(name)
    return guests


def live_free_participants(title: str, description: str, hosts: tuple[str, ...]) -> list[str]:
    people = list(hosts)
    for guest in extract_guests(title):
        if guest not in people:
            people.append(guest)
    return people


def _forms(name: str, allow_first: bool) -> list[tuple[str, int]]:
    parts = [part for part in re.split(r"\s+", name.strip()) if part]
    forms = [(name.lower(), 3)]
    if len(parts) >= 2:
        forms.append((parts[-1].lower(), 2))
    if allow_first and parts:
        forms.append((parts[0].lower(), 1))
    # Longest form first so "josh howerton" wins over "josh".
    return sorted(forms, key=lambda item: len(item[0]), reverse=True)


def map_speakers(utterances: list[Utterance], candidates: list[str]) -> dict[str, str]:
    """Map diarization labels to real names using self-introductions."""
    labels = []
    for utterance in utterances:
        if utterance.raw_label and utterance.raw_label not in labels:
            labels.append(utterance.raw_label)
    if not labels or not candidates:
        return {}

    firsts: dict[str, list[str]] = {}
    for name in candidates:
        first = name.split()[0].lower()
        firsts.setdefault(first, []).append(name)
    unique_first = {first for first, names in firsts.items() if len(names) == 1}

    early: dict[str, str] = {label: "" for label in labels}
    for utterance in utterances:
        if not utterance.raw_label or utterance.start > 180:
            continue
        early[utterance.raw_label] = (early[utterance.raw_label] + " " + utterance.text).strip()

    scores: list[tuple[int, str, str]] = []
    for label, text in early.items():
        haystack = " " + text.lower() + " "
        for name in candidates:
            best = 0
            for form, weight in _forms(name, allow_first=name.split()[0].lower() in unique_first):
                patterns = (
                    rf"\bi(?:'m| am)\s+{re.escape(form)}\b",
                    rf"\bthis is\s+{re.escape(form)}\b",
                    rf"\bmy name is\s+{re.escape(form)}\b",
                    rf"\b{re.escape(form)}\s+here\b",
                )
                if any(re.search(pattern, haystack) for pattern in patterns):
                    best = max(best, weight)
            if best:
                scores.append((best, label, name))

    scores.sort(key=lambda item: item[0], reverse=True)
    mapping: dict[str, str] = {}
    used_names: set[str] = set()
    for _score, label, name in scores:
        if label in mapping or name in used_names:
            continue
        mapping[label] = name
        used_names.add(name)
    return mapping


def apply_speakers(
    utterances: list[Utterance],
    show: str,
    preacher: str | None,
    participants: list[str],
    overrides: dict[str, str] | None = None,
) -> list[Utterance]:
    overrides = overrides or {}
    if show == "sermon":
        return [
            Utterance(u.start, u.end, u.text, u.raw_label, preacher)
            for u in utterances
        ]
    mapping = map_speakers(utterances, participants)
    mapping.update({key: value for key, value in overrides.items() if value})
    labeled = []
    for utterance in utterances:
        speaker = mapping.get(utterance.raw_label or "", None) if utterance.raw_label else None
        labeled.append(Utterance(utterance.start, utterance.end, utterance.text, utterance.raw_label, speaker))
    return labeled
