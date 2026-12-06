"""Command line: sync the archive, relabel a speaker, or serve the app."""

from __future__ import annotations

import argparse
import logging
import os

import uvicorn

from app.config import get_settings, resolve_activity_path
from app.db import connect, prepare_catalog, relabel
from app.pipeline import run_sync


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("huggingface_hub").setLevel(logging.WARNING)
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    parser = argparse.ArgumentParser(description="Lakepointe sermon and Live Free archive")
    sub = parser.add_subparsers(dest="command", required=True)

    sync = sub.add_parser("sync", help="Fetch new episodes and index any that are not done")
    sync.add_argument("--limit", type=int, default=None, help="Only process this many pending episodes")
    sync.add_argument(
        "--upgrade",
        action="store_true",
        help="Re-transcribe episodes that used a different provider (for speaker diarization)",
    )
    sync.add_argument("--match-only", action="store_true", help="Match YouTube videos without transcribing")
    sync.add_argument("--show", choices=["sermon", "live_free"], default=None, help="Only index this show")

    relabel_cmd = sub.add_parser("relabel", help="Correct a diarized speaker without re-transcribing")
    relabel_cmd.add_argument("episode_id")
    relabel_cmd.add_argument("raw_label")
    relabel_cmd.add_argument("name")

    sub.add_parser("serve", help="Start the local search page and API")
    args = parser.parse_args(argv)
    settings = get_settings()

    if args.command == "sync":
        summary = run_sync(settings, limit=args.limit, upgrade=args.upgrade, match_only=args.match_only, show=args.show)
        print(summary)
        return
    if args.command == "relabel":
        conn = connect(settings.database_path)
        updated = relabel(conn, args.episode_id, args.raw_label, args.name)
        print(f"Updated {updated} segments to {args.name}")
        conn.close()
        return
    if args.command == "serve":
        ready = prepare_catalog(settings.database_path, resolve_activity_path(settings))
        logging.getLogger("lp").info("Activity log ready: %s", ready)
        uvicorn.run("app.api:app", host=settings.host, port=settings.port, reload=False)


if __name__ == "__main__":
    main()
