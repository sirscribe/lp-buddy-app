"""Merge timed utterances into passage-sized chunks."""

from __future__ import annotations

from dataclasses import dataclass

from app.speakers import Utterance


@dataclass(frozen=True)
class Chunk:
    speaker: str | None
    raw_label: str | None
    start: float
    end: float
    text: str


def chunk_utterances(utterances: list[Utterance], max_sec: float = 80, max_chars: int = 800) -> list[Chunk]:
    chunks: list[Chunk] = []
    buffer: list[Utterance] = []

    def flush() -> None:
        if not buffer:
            return
        text = " ".join(item.text for item in buffer).strip()
        if text:
            chunks.append(
                Chunk(
                    speaker=buffer[0].speaker,
                    raw_label=buffer[0].raw_label,
                    start=buffer[0].start,
                    end=buffer[-1].end,
                    text=text,
                )
            )
        buffer.clear()

    for utterance in utterances:
        if not utterance.text.strip():
            continue
        if buffer:
            same_voice = buffer[0].speaker == utterance.speaker and buffer[0].raw_label == utterance.raw_label
            too_long = utterance.start - buffer[0].start >= max_sec
            too_big = sum(len(item.text) for item in buffer) + len(utterance.text) > max_chars
            if not same_voice or too_long or too_big:
                flush()
        buffer.append(utterance)
    flush()
    return [chunk for chunk in chunks if len(chunk.text) >= 40] or chunks
