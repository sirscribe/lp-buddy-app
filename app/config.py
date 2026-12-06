"""Runtime settings loaded from the environment and an optional .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent

SERMON_FEED = "https://feeds.megaphone.fm/HAEEH6903630713"
LIVE_FREE_FEED = "https://feeds.megaphone.fm/HAEEH8788670682"
YOUTUBE_CHANNEL = "Lakepointe Church"

DEFAULT_HOSTS = ("Josh Howerton", "Carlos Erazo", "Paul Cunningham")


@dataclass(frozen=True)
class Settings:
    database_path: Path
    since: datetime
    min_duration_sec: int
    transcribe_provider: str
    deepgram_api_key: str | None
    assemblyai_api_key: str | None
    openai_api_key: str | None
    anthropic_api_key: str | None
    chat_model: str
    embed_provider: str
    whisper_model: str
    sync_interval_hours: int
    host: str
    port: int
    model_cache: Path
    access_code: str | None
    admin_password: str | None
    activity_path: Path | None = None
    agent_key: str | None = None
    partner_key: str | None = None
    partner_asks_per_hour: int = 60


def _path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    return path


def resolve_provider(explicit: str | None, deepgram: str | None, assembly: str | None) -> str:
    if explicit:
        return explicit.strip().lower()
    if deepgram:
        return "deepgram"
    if assembly:
        return "assemblyai"
    return "youtube_captions"


def resolve_activity_path(settings: Settings) -> Path:
    if settings.activity_path is not None:
        return settings.activity_path
    return settings.database_path.with_name("activity.sqlite")


def get_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    deepgram = os.environ.get("DEEPGRAM_API_KEY") or None
    assembly = os.environ.get("ASSEMBLYAI_API_KEY") or None
    since_raw = os.environ.get("SINCE", "2025-01-01")
    since_date = date.fromisoformat(since_raw)
    since = datetime(since_date.year, since_date.month, since_date.day)
    database_path = _path(os.environ.get("DATABASE_PATH", "data/lp.sqlite"))
    return Settings(
        database_path=database_path,
        activity_path=_path(os.environ["ACTIVITY_PATH"]) if os.environ.get("ACTIVITY_PATH") else database_path.with_name("activity.sqlite"),
        since=since,
        min_duration_sec=int(os.environ.get("MIN_DURATION_SEC", "900")),
        transcribe_provider=resolve_provider(
            os.environ.get("TRANSCRIBE_PROVIDER"), deepgram, assembly
        ),
        deepgram_api_key=deepgram,
        assemblyai_api_key=assembly,
        openai_api_key=os.environ.get("OPENAI_API_KEY") or None,
        anthropic_api_key=(os.environ.get("ANTHROPIC_API_KEY") or "").strip() or None,
        chat_model=os.environ.get("CHAT_MODEL", "claude-haiku-4-5-20251001"),
        embed_provider=(os.environ.get("EMBED_PROVIDER") or "local").strip().lower(),
        whisper_model=os.environ.get("WHISPER_MODEL", "distil-small.en"),
        sync_interval_hours=int(os.environ.get("SYNC_INTERVAL_HOURS", "24")),
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
        model_cache=_path(os.environ.get("MODEL_CACHE", "data/models")),
        access_code=(os.environ.get("ACCESS_CODE") or "").strip() or None,
        admin_password=(os.environ.get("ADMIN_PW") or "").strip() or None,
        agent_key=(os.environ.get("AGENT_KEY") or "").strip() or None,
        partner_key=(os.environ.get("PARTNER_KEY") or "").strip() or None,
        partner_asks_per_hour=int(os.environ.get("PARTNER_ASKS_PER_HOUR", "60")),
    )
