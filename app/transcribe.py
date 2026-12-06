"""Transcript providers. Speech APIs label speakers; captions are the fallback."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from app.config import Settings
from app.speakers import Utterance
from app.textutil import clean_caption


class TranscriptError(RuntimeError):
    pass


class TranscriptBlocked(TranscriptError):
    """YouTube is refusing caption downloads. The sync should stop and resume later."""


def _post_json(url: str, payload: dict, headers: dict, timeout: int = 120) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **headers},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def _get_json(url: str, headers: dict, timeout: int = 60) -> dict:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def transcribe_deepgram(audio_url: str, api_key: str, diarize: bool) -> list[Utterance]:
    query = "model=nova-3&smart_format=true&punctuate=true&utterances=true"
    if diarize:
        query += "&diarize=true"
    payload = _post_json(
        f"https://api.deepgram.com/v1/listen?{query}",
        {"url": audio_url},
        {"Authorization": f"Token {api_key}"},
        timeout=600,
    )
    utterances = ((payload.get("results") or {}).get("utterances")) or []
    results = []
    for utterance in utterances:
        text = clean_caption(utterance.get("transcript") or "")
        if not text:
            continue
        raw = None
        if diarize and utterance.get("speaker") is not None:
            raw = f"Speaker {utterance['speaker']}"
        results.append(
            Utterance(
                start=float(utterance.get("start") or 0),
                end=float(utterance.get("end") or 0),
                text=text,
                raw_label=raw,
            )
        )
    return results


def transcribe_assemblyai(audio_url: str, api_key: str, diarize: bool) -> list[Utterance]:
    headers = {"Authorization": api_key}
    created = _post_json(
        "https://api.assemblyai.com/v2/transcript",
        {
            "audio_url": audio_url,
            "speaker_labels": diarize,
            "speech_models": ["universal-2"],
        },
        headers,
    )
    transcript_id = created["id"]
    deadline = time.time() + 60 * 30
    payload = created
    while payload.get("status") not in {"completed", "error"}:
        if time.time() > deadline:
            raise TranscriptError("AssemblyAI transcript timed out")
        time.sleep(5)
        payload = _get_json(f"https://api.assemblyai.com/v2/transcript/{transcript_id}", headers)
    if payload.get("status") == "error":
        raise TranscriptError(payload.get("error") or "AssemblyAI transcript failed")
    results = []
    for utterance in payload.get("utterances") or []:
        text = clean_caption(utterance.get("text") or "")
        if not text:
            continue
        raw = f"Speaker {utterance['speaker']}" if diarize and utterance.get("speaker") else None
        results.append(
            Utterance(
                start=float(utterance.get("start") or 0) / 1000,
                end=float(utterance.get("end") or 0) / 1000,
                text=text,
                raw_label=raw,
            )
        )
    if results:
        return results
    text = clean_caption(payload.get("text") or "")
    if not text:
        return []
    return [Utterance(0, 0, text, None)]


def _caption_utterances(video_id: str) -> list[Utterance]:
    from youtube_transcript_api import YouTubeTranscriptApi

    api = YouTubeTranscriptApi()
    try:
        fetched = api.fetch(video_id, languages=("en", "en-US", "en-GB"))
    except Exception:
        transcript = api.list(video_id).find_transcript(("en", "en-US", "en-GB"))
        fetched = transcript.fetch()
    results = []
    for snippet in fetched:
        text = clean_caption(snippet.text)
        if not text:
            continue
        start = float(snippet.start)
        results.append(Utterance(start, start + float(snippet.duration), text, None))
    return results


def transcribe_youtube_captions(video_id: str) -> list[Utterance]:
    from app.youtube import looks_like_block

    last: Exception | None = None
    for attempt in range(3):
        try:
            return _caption_utterances(video_id)
        except Exception as exc:
            last = exc
            if looks_like_block(exc):
                raise TranscriptBlocked(str(exc)) from exc
            message = str(exc).lower()
            permanent = any(token in message for token in ("disabled", "no transcript", "unavailable"))
            if permanent or attempt == 2:
                raise
            time.sleep(1.5)
    raise last or TranscriptError("No captions")


_WHISPER = None


def transcribe_local(audio_url: str, cache_dir, model_name: str) -> list[Utterance]:
    import os
    import tempfile

    from faster_whisper import WhisperModel

    global _WHISPER
    cache_dir.mkdir(parents=True, exist_ok=True)
    if _WHISPER is None:
        _WHISPER = WhisperModel(
            model_name,
            device="cpu",
            compute_type="int8",
            download_root=str(cache_dir),
            cpu_threads=max(1, (os.cpu_count() or 4) - 1),
        )
    handle = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
    path = handle.name
    handle.close()
    try:
        request = urllib.request.Request(audio_url, headers={"User-Agent": "LP-Buddy/1.0"})
        with urllib.request.urlopen(request, timeout=180) as response, open(path, "wb") as out:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        segments, _info = _WHISPER.transcribe(
            path,
            language="en",
            vad_filter=True,
            beam_size=1,
            best_of=1,
            condition_on_previous_text=False,
        )
        results = []
        for segment in segments:
            text = clean_caption(segment.text)
            if text:
                results.append(Utterance(float(segment.start), float(segment.end), text, None))
        return results
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def fetch_transcript(episode: dict, settings: Settings) -> tuple[str, list[Utterance]]:
    provider = settings.transcribe_provider
    show = episode["show"]
    diarize = show == "live_free"
    if provider == "deepgram":
        if not settings.deepgram_api_key:
            raise TranscriptError("DEEPGRAM_API_KEY is not set")
        return provider, transcribe_deepgram(episode["audio_url"], settings.deepgram_api_key, diarize)
    if provider == "assemblyai":
        if not settings.assemblyai_api_key:
            raise TranscriptError("ASSEMBLYAI_API_KEY is not set")
        return provider, transcribe_assemblyai(episode["audio_url"], settings.assemblyai_api_key, diarize)
    if provider == "local":
        return provider, transcribe_local(episode["audio_url"], settings.model_cache, settings.whisper_model)
    if provider != "youtube_captions":
        raise TranscriptError(f"Unknown transcript provider: {provider}")
    if not episode.get("youtube_id"):
        raise TranscriptError("No matching YouTube video for captions")
    return provider, transcribe_youtube_captions(episode["youtube_id"])
