"""Tests for filtering, matching, speakers, indexing, and cited answers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.answer import (
    MISSING_PASSAGE,
    Citation,
    _model_answer,
    _parse_expansions,
    _quotations,
    _summary_problems,
    answer_question,
    canon_janna,
    expand_short_query,
    resolve_saved_sources,
)
from app.chunking import chunk_utterances
from app.config import Settings
from app.db import (
    admin_overview,
    agent_usage,
    clear_searches,
    searches_csv,
    connect,
    connect_activity,
    ensure_share_token,
    get_search,
    migrate_activity,
    prepare_catalog,
    rebuild_segment_fts,
    record_click,
    list_catalog,
    record_search,
    relabel,
    replace_segments,
    set_episode_state,
    upsert_episode,
)
from app.feeds import EpisodeDraft, parse_feed
from app.pipeline import sync_catalog, sync_is_due
from app.transcribe import TranscriptBlocked
from app.retrieve import VectorIndex, fts_query, resolve_scope
from app.speakers import Utterance, map_speakers, sermon_speaker
from app.textutil import episode_account, episode_topics, youtube_url
from app.youtube import (
    VideoHit,
    choose_by_duration,
    choose_video,
    comparable_headline,
    containment,
    parse_chapters,
    published_within_days,
    tokens,
    topical_chapters,
)

FEED = """<?xml version="1.0"?>
<rss><channel>
  <item>
    <title>God and Predestination | There Is More | Pastor Josh Howerton</title>
    <pubDate>Sun, 27 Sep 2026 18:25:00 -0000</pubDate>
    <itunes:duration xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">2561</itunes:duration>
    <guid>sermon-1</guid>
    <enclosure url="https://example.com/sermon.mp3" type="audio/mpeg"/>
    <description>A weekend message.</description>
  </item>
  <item>
    <title>Welcome trailer</title>
    <pubDate>Fri, 24 Jan 2025 12:00:00 -0000</pubDate>
    <itunes:duration xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">180</itunes:duration>
    <guid>short-1</guid>
    <enclosure url="https://example.com/short.mp3" type="audio/mpeg"/>
  </item>
  <item>
    <title>Old message | Pastor Josh Howerton</title>
    <pubDate>Sun, 15 Dec 2024 18:00:00 -0000</pubDate>
    <itunes:duration xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">2400</itunes:duration>
    <guid>old-1</guid>
    <enclosure url="https://example.com/old.mp3" type="audio/mpeg"/>
  </item>
  <item>
    <title>Does God PREDESTINE Some People to HELL!? (ft. Philip Anthony Mitchell) | Live Free with Josh Howerton</title>
    <pubDate>Mon, 31 Aug 2026 10:00:00 -0000</pubDate>
    <itunes:duration xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">5400</itunes:duration>
    <guid>live-1</guid>
    <description>Pastors Josh, Carlos, and Paul talk with a guest.</description>
    <enclosure url="https://example.com/live.mp3" type="audio/mpeg"/>
  </item>
</channel></rss>
"""


class HashEmbedder:
    def embed_passages(self, texts):
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str):
        vector = [0.0] * 32
        for token in text.lower().split():
            bucket = hashlib.md5(token.encode()).digest()[0] % 32
            vector[bucket] += 1.0
        norm = sum(value * value for value in vector) ** 0.5 or 1.0
        return [value / norm for value in vector]


def index_episode(
    conn,
    episode_id: str,
    show: str,
    published_at: str,
    chunks: list[str],
    title: str | None = None,
    speaker: str | None = None,
) -> None:
    if speaker is None and show == "sermon":
        speaker = "Josh Howerton"
    draft = EpisodeDraft(
        id=episode_id,
        show=show,
        title=title or f"{show} {episode_id}",
        description="",
        published_at=published_at,
        duration_sec=1800,
        audio_url="https://example.com/audio.mp3",
        preacher=speaker,
        participants=(speaker,) if speaker else ("Josh Howerton",),
    )
    upsert_episode(conn, draft, "2026-09-29T00:00:00+00:00")
    replace_segments(
        conn,
        episode_id,
        [(speaker, None, index * 40, index * 40 + 30, text) for index, text in enumerate(chunks)],
    )
    rebuild_segment_fts(conn, episode_id)
    set_episode_state(conn, episode_id, status="indexed")


def settings(path: Path) -> Settings:
    return Settings(
        database_path=path,
        since=datetime(2025, 1, 1),
        min_duration_sec=900,
        transcribe_provider="youtube_captions",
        deepgram_api_key=None,
        assemblyai_api_key=None,
        openai_api_key=None,
        anthropic_api_key=None,
        chat_model="claude-haiku-4-5-20251001",
        embed_provider="local",
        whisper_model="tiny.en",
        sync_interval_hours=24,
        host="127.0.0.1",
        port=8000,
        model_cache=path.parent / "models",
        access_code=None,
        admin_password=None,
    )


class CatalogTests(unittest.TestCase):
    def test_feed_filters_and_speakers(self):
        sermons = parse_feed(FEED, "sermon", datetime(2025, 1, 1), 900)
        sermon_ids = {item.id for item in sermons}
        self.assertIn("sermon-1", sermon_ids)
        self.assertNotIn("short-1", sermon_ids)
        self.assertNotIn("old-1", sermon_ids)
        sermon = next(item for item in sermons if item.id == "sermon-1")
        self.assertEqual(sermon.preacher, "Josh Howerton")
        live = parse_feed(FEED, "live_free", datetime(2025, 1, 1), 900)
        episode = next(item for item in live if item.id == "live-1")
        self.assertIn("Philip Anthony Mitchell", episode.participants)
        self.assertIn("Josh Howerton", episode.participants)

    def test_known_sermon_speakers(self):
        titles = {
            "God Wants You To Pour Yourself OUT | Fight The Good Fight | Pastor Josh Howerton": "Josh Howerton",
            "How to Forgive Someone Who Hurt You | En Fuego | Pastor Mike Breaux": "Mike Breaux",
            "This Will Change How You Share JESUS | Investigating Jesus | David Nasser": "David Nasser",
            "5 Proofs That The Supernatural is REAL | Seeing The Supernatural | Lee Strobel": "Lee Strobel",
            "The Road to Happiness | The Rebel Way | Pastor Mike Breaux & Jodi Hickerson": "Mike Breaux & Jodi Hickerson",
        }
        for title, speaker in titles.items():
            self.assertEqual(sermon_speaker(title), speaker, title)

    def test_choose_message_not_worship_or_clip(self):
        hits = [
            VideoHit("full", "God Wants You To Pour Yourself OUT | Pastor Josh Howerton | Full Worship Experience", "Lakepointe Church", 93 * 60),
            VideoHit("msg", "God Wants You To Pour Yourself OUT | Pastor Josh Howerton", "Lakepointe Church", 42 * 60),
            VideoHit("clip", "God Wants You To Pour Yourself OUT", "Lakepointe Church", 180),
            VideoHit("other", "God Wants You To Pour Yourself OUT | Pastor Josh Howerton", "Howerton audio", 42 * 60),
        ]
        chosen = choose_video(
            "sermon",
            "God Wants You To Pour Yourself OUT | Fight The Good Fight | Pastor Josh Howerton",
            2561,
            hits,
        )
        self.assertEqual(chosen.video_id, "msg")

    def test_live_free_match_rejects_lookalikes(self):
        hits = [
            VideoHit("right", "Does God PREDESTINE Some People to HELL!? | Live Free with Josh Howerton", "Lakepointe Church", 95 * 60),
            VideoHit("sermon", "What Jesus REALLY Said About Hell | Pastor Josh Howerton", "Lakepointe Church", 45 * 60),
            VideoHit("other", "How can a LOVING God send people to HELL!? | Live Free with Josh Howerton", "Lakepointe Church", 101 * 60),
        ]
        chosen = choose_video(
            "live_free",
            "Does God PREDESTINE Some People to HELL!? | Live Free with Josh Howerton",
            95 * 60,
            hits,
        )
        self.assertEqual(chosen.video_id, "right")

    def test_duration_fallback_for_retitled_upload(self):
        central = timezone(timedelta(hours=-5))
        published = datetime(2026, 8, 31, 15, 0, tzinfo=central)
        uploaded = published - timedelta(minutes=8)
        hits = [
            VideoHit("rewritten", "What Most Christians Get WRONG About Their Salvation | Live Free", "Lakepointe Church", 4940, uploaded),
            VideoHit("worship", "Can a Christian LOSE Their Salvation? | Full Worship Experience", "Lakepointe Church", 4979, uploaded),
            VideoHit("other", "Another episode | Live Free", "Lakepointe Church", 5200, uploaded),
        ]
        chosen = choose_by_duration("live_free", 4979, hits, published)
        self.assertEqual(chosen.video_id, "rewritten")
        closer = hits + [VideoHit("also", "A second cut | Live Free", "Lakepointe Church", 4975, uploaded)]
        self.assertEqual(choose_by_duration("live_free", 4979, closer, published).video_id, "also")

    def test_retitled_sermon_matches_a_shorter_upload_from_the_same_weekend(self):
        # Dec 6 2026, 1:40 PM CT. The message upload shares no headline words.
        central = timezone(timedelta(hours=-6))
        published = datetime(2026, 12, 6, 13, 40, tzinfo=central)
        uploaded = datetime(2026, 12, 6, 13, 37, tzinfo=central)
        sermon = "When Faith Feels Quiet | Anchored"
        video_title = "The Spiritual Battle Behind the Christmas Story | Pastor Josh Howerton"
        video = VideoHit("o8L4qihzSl4", video_title, "Lakepointe Church", 2340, uploaded)
        self.assertEqual(
            containment(tokens(comparable_headline(sermon)), tokens(comparable_headline(video_title))),
            0,
        )
        self.assertIsNone(choose_video("sermon", sermon, 2384, [video]))
        self.assertEqual(choose_by_duration("sermon", 2384, [video], published).video_id, "o8L4qihzSl4")
        from_player = VideoHit(
            "o8L4qihzSl4",
            video_title,
            "Lakepointe Church",
            2340,
            "2026-12-06T11:37:43-08:00",
        )
        self.assertEqual(choose_by_duration("sermon", 2384, [from_player], published).video_id, "o8L4qihzSl4")

        late = VideoHit("o8L4qihzSl4", video_title, "Lakepointe Church", 2340, uploaded + timedelta(days=3))
        self.assertIsNone(choose_by_duration("sermon", 2384, [late], published))

        full_worship = VideoHit(
            "worship",
            "Sunday Morning | Full Worship Experience",
            "Lakepointe Church",
            4000,
            uploaded,
        )
        long_cut = VideoHit("long", "Sunday Morning Gathering", "Lakepointe Church", 4000, uploaded)
        self.assertIsNone(choose_by_duration("sermon", 2384, [full_worship], published))
        self.assertIsNone(choose_by_duration("sermon", 2384, [long_cut], published))

        # 2324s is 60s shorter, so it qualifies, and 2340s is closer.
        farther = VideoHit("farther", "Another cut of the morning", "Lakepointe Church", 2324, uploaded)
        longer = VideoHit("longer", "Another cut of the morning", "Lakepointe Church", 2390, uploaded)
        self.assertEqual(choose_by_duration("sermon", 2384, [farther], published).video_id, "farther")
        self.assertIsNone(choose_by_duration("sermon", 2384, [longer], published))
        self.assertEqual(
            choose_by_duration("sermon", 2384, [farther, longer, video], published).video_id,
            "o8L4qihzSl4",
        )

        # 11:30 PM CT on Dec 4 is Dec 5 in UTC (one UTC day away) but two Chicago days away.
        off_by_two = VideoHit(
            "off",
            "Another cut of the morning",
            "Lakepointe Church",
            2340,
            datetime(2026, 12, 4, 23, 30, tzinfo=central),
        )
        self.assertIsNone(choose_by_duration("sermon", 2384, [off_by_two], published))
        # 12:30 AM CT on Dec 5 is the previous Chicago day, more than 24 hours earlier.
        previous_day = VideoHit(
            "previous",
            "Another cut of the morning",
            "Lakepointe Church",
            2340,
            datetime(2026, 12, 5, 0, 30, tzinfo=central),
        )
        self.assertEqual(choose_by_duration("sermon", 2384, [previous_day], published).video_id, "previous")

        bare = VideoHit("o8L4qihzSl4", video_title, "Lakepointe Church", 2340)

        def lookup(video_id):
            self.assertEqual(video_id, "o8L4qihzSl4")
            return uploaded

        self.assertEqual(choose_by_duration("sermon", 2384, [bare], published, lookup).video_id, "o8L4qihzSl4")

    def test_speaker_mapping_and_relabel_without_retranscribe(self):
        utterances = [
            Utterance(1, 5, "I'm Josh Howerton, welcome to Live Free.", "Speaker 0"),
            Utterance(6, 10, "And I'm Paul Cunningham.", "Speaker 1"),
            Utterance(12, 30, "Carlos Erazo here. Predestination is the question.", "Speaker 2"),
        ]
        mapping = map_speakers(utterances, ["Josh Howerton", "Carlos Erazo", "Paul Cunningham", "Philip Anthony Mitchell"])
        self.assertEqual(mapping["Speaker 0"], "Josh Howerton")
        self.assertEqual(mapping["Speaker 1"], "Paul Cunningham")
        self.assertEqual(mapping["Speaker 2"], "Carlos Erazo")

    def test_citation_timestamp_link(self):
        self.assertEqual(
            youtube_url("abc123", 125.8),
            "https://www.youtube.com/watch?v=abc123&t=125s",
        )

    def test_chunks_keep_speaker_turns(self):
        chunks = chunk_utterances(
            [
                Utterance(0, 10, "First thought about grace in this sermon today.", None, "Josh Howerton"),
                Utterance(11, 20, "Second thought continues the same point clearly.", None, "Josh Howerton"),
                Utterance(21, 40, "A different person picks up the conversation now.", None, "Paul Cunningham"),
            ]
        )
        self.assertEqual(chunks[0].speaker, "Josh Howerton")
        self.assertEqual(chunks[-1].speaker, "Paul Cunningham")
        self.assertGreater(len(chunks), 1)

    def test_sync_indexes_once_and_answers_with_link(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            drafts = [item for item in parse_feed(FEED, "sermon", datetime(2025, 1, 1), 900) if item.id == "sermon-1"]
            calls = {"n": 0}

            def search(_query):
                return [
                    VideoHit("full", "God and Predestination | Full Worship Experience", "Lakepointe Church", 180 * 60),
                    VideoHit("msg", "God and Predestination | Pastor Josh Howerton", "Lakepointe Church", 2500),
                ]

            def transcribe(episode, _settings):
                calls["n"] += 1
                return "youtube_captions", [
                    Utterance(90, 120, "Predestination, in this passage, is about God's choice and not our resume.", None),
                ]

            current = settings(path)
            try:
                first = sync_catalog(conn, drafts, current, search, transcribe, HashEmbedder())
                second = sync_catalog(conn, drafts, current, search, transcribe, HashEmbedder())
                self.assertEqual(first["processed"], 1)
                self.assertEqual(second["processed"], 0)
                self.assertEqual(calls["n"], 1)
                result = answer_question(conn, "What do they say about predestination?", HashEmbedder(), VectorIndex(), current)
                self.assertTrue(result["citations"])
                self.assertIn("youtube.com/watch?v=msg&t=", result["citations"][0]["youtube_url"])
                self.assertEqual(result["citations"][0]["speaker"], "Josh Howerton")
                self.assertIn("Predestination", result["citations"][0]["text"])
                self.assertNotIn(result["citations"][0]["text"], result["answer"])
                missing = answer_question(conn, "do they mention molinism?", HashEmbedder(), VectorIndex(), current)
                self.assertEqual(missing["citations"], [])
                self.assertIn("Nothing", missing["answer"])
                updated = relabel(conn, "sermon-1", "Speaker 0", "Someone Else")
                self.assertEqual(updated, 0)
            finally:
                conn.close()

    def test_a_caption_block_on_a_new_episode_is_remembered(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            drafts = [item for item in parse_feed(FEED, "sermon", datetime(2025, 1, 1), 900) if item.id == "sermon-1"]

            def search(_query):
                return [VideoHit("msg", "God and Predestination | Pastor Josh Howerton", "Lakepointe Church", 2500)]

            def transcribe(_episode, _settings):
                raise TranscriptBlocked("IpBlocked")

            try:
                summary = sync_catalog(conn, drafts, settings(path), search, transcribe, HashEmbedder())
                row = conn.execute("SELECT status, error, youtube_id FROM episodes WHERE id = 'sermon-1'").fetchone()
                listed = list_catalog(conn)
            finally:
                conn.close()

            self.assertEqual(summary["created"], 1)
            self.assertEqual(summary["processed"], 0)
            self.assertEqual(summary["failed"], 1)
            self.assertEqual(row["status"], "matched")
            self.assertEqual(row["youtube_id"], "msg")
            self.assertIn("will retry", row["error"])
            self.assertEqual(listed["episodes"], [])

    def test_keyword_hits_are_not_diluted_by_other_episodes(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            drafts = [
                item
                for item in parse_feed(FEED, "sermon", datetime(2025, 1, 1), 900)
                if item.id == "sermon-1"
            ] + [
                item
                for item in parse_feed(FEED, "live_free", datetime(2025, 1, 1), 900)
                if item.id == "live-1"
            ]

            def search(query):
                if "live free" in query.lower():
                    return [
                        VideoHit(
                            "pod",
                            "Does God PREDESTINE Some People to HELL!? | Live Free with Josh Howerton",
                            "Lakepointe Church",
                            5400,
                        )
                    ]
                return [
                    VideoHit("msg", "God and Predestination | Pastor Josh Howerton", "Lakepointe Church", 2500),
                ]

            def transcribe(episode, _settings):
                if episode["id"] == "live-1":
                    return "deepgram", [
                        Utterance(10, 40, "Forgiveness is the theme of this whole conversation about grace.", "Speaker 0"),
                    ]
                return "youtube_captions", [
                    Utterance(90, 120, "This weekend message is about marriage and covenant faithfulness.", None),
                ]

            try:
                sync_catalog(conn, drafts, settings(path), search, transcribe, HashEmbedder())
                result = answer_question(conn, "What do they say about forgiveness?", HashEmbedder(), VectorIndex(), settings(path))
                self.assertTrue(result["citations"])
                self.assertTrue(all(item["episode_id"] == "live-1" for item in result["citations"]))
            finally:
                conn.close()

    def test_question_framing_does_not_widen_the_topic(self):
        self.assertEqual(fts_query("marriage"), '"marriage"')
        self.assertEqual(fts_query("What do they have to say about marriage"), '"marriage"')
        self.assertEqual(
            fts_query("What do they say about fellowship and life groups"),
            '("fellowship" AND "life") OR ("fellowship" AND "groups") OR ("life" AND "groups")',
        )
        self.assertEqual(
            fts_query("Power of the holy spirit"),
            '("Power" AND "holy") OR ("Power" AND "spirit") OR ("holy" AND "spirit")',
        )
        self.assertEqual(
            fts_query("Historical Christianity in America"),
            '("Historical" AND "Christianity") OR ("Historical" AND "America") OR ("Christianity" AND "America")',
        )
        self.assertEqual(
            fts_query("has pastor paul been to israel"),
            '"Paul Cunningham" AND "israel"',
        )
        self.assertEqual(fts_query("what did paul say about israel"), '"paul" AND "israel"')
        self.assertEqual(
            fts_query("Josh Howerton date night questions with Jana, how can I bless you"),
            '("date" AND "night" AND "questions") OR ("date" AND "night" AND "bless") OR '
            '("date" AND "questions" AND "bless") OR ("night" AND "questions" AND "bless")',
        )
        served = fts_query("date night questions ask my wife how can I serve you this week")
        self.assertIn('"date"', served)
        self.assertIn('"serve"', served)
        self.assertNotIn("Jana", served)
        self.assertNotIn("Howerton", served)
        self.assertEqual(
            fts_query("josh howerton date night questions with jana, how can I bless you"),
            fts_query("Josh Howerton date night questions with Jana, how can I bless you"),
        )
        self.assertEqual(fts_query("Janna Howerton"), '("Janna" OR "Jana" OR "Janet")')
        self.assertEqual(fts_query("what did josh say about jana"), '("Janna" OR "Jana" OR "Janet")')
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            try:
                index_episode(
                    conn,
                    "marriage",
                    "sermon",
                    "2026-09-27T18:00:00+00:00",
                    ["This weekend message is about marriage and covenant faithfulness."],
                )
                index_episode(
                    conn,
                    "filler",
                    "sermon",
                    "2026-09-20T18:00:00+00:00",
                    [
                        "They have a lot to say in this opening passage today.",
                        "Life is a gift discussed in this sermon today.",
                        "The holy one is named in this passage today.",
                        "Christianity comes up in this sermon today.",
                    ],
                )
                current = settings(path)
                index = VectorIndex()
                topic = answer_question(conn, "marriage", HashEmbedder(), index, current)
                framed = answer_question(
                    conn,
                    "What do they have to say about marriage",
                    HashEmbedder(),
                    index,
                    current,
                )
                self.assertEqual(topic["places"], 1)
                self.assertEqual(framed["places"], topic["places"])
                self.assertEqual(framed["citations"][0]["episode_id"], "marriage")
                groups = answer_question(
                    conn,
                    "What do they say about fellowship and life groups",
                    HashEmbedder(),
                    index,
                    current,
                )
                self.assertEqual(groups["places"], 0)
                index_episode(
                    conn,
                    "groups",
                    "live_free",
                    "2026-09-28T18:00:00+00:00",
                    ["Fellowship in our life groups is the point of this conversation today."],
                )
                groups = answer_question(
                    conn,
                    "What do they say about fellowship and life groups",
                    HashEmbedder(),
                    VectorIndex(),
                    current,
                )
                self.assertEqual(groups["places"], 1)
                self.assertEqual(groups["citations"][0]["episode_id"], "groups")
            finally:
                conn.close()

    def test_a_paraphrased_date_night_question_still_finds_the_passage(self):
        blessing = (
            "It's this question on a date night. "
            "What are three ways I'm blessing you right now? What's one way I could bless you more? "
            "What are three ways I'm blessing you right now? What's one way I could bless you more? "
            "It's essentially asking how I can bless you more."
        )
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            try:
                index_episode(
                    conn,
                    "building-blocks",
                    "sermon",
                    "2025-08-24T18:00:00+00:00",
                    [blessing],
                    title="The Building Blocks For Godly Dating | Pastor Josh Howerton",
                )
                index_episode(
                    conn,
                    "dresses",
                    "live_free",
                    "2026-01-15T18:00:00+00:00",
                    ["Jana's date night dresses are a blessing, and the questions about the fight went long."],
                    title="NEVER Say These 6 Things in a Fight",
                )
                index_episode(
                    conn,
                    "serve-week",
                    "live_free",
                    "2026-02-01T18:00:00+00:00",
                    ["Ask your wife how you can serve her this week and write it on the calendar."],
                    title="Serving Your Wife This Week",
                )
                index_episode(
                    conn,
                    "beatitudes",
                    "sermon",
                    "2025-03-02T18:00:00+00:00",
                    ["Blessed are the poor in spirit. Blessed are those who mourn. Three blessings follow this prayer."],
                    title="The Road to Happiness | Pastor Mike Breaux",
                    speaker="Mike Breaux",
                )
                index_episode(
                    conn,
                    "sabbath",
                    "sermon",
                    "2025-04-06T18:00:00+00:00",
                    ["This Sabbath we are blessed three times over, and the closing prayer sends us out."],
                    title="A Sabbath Sermon",
                )
                for number in range(12):
                    index_episode(
                        conn,
                        f"beatitude-{number}",
                        "sermon",
                        "2025-03-02T18:00:00+00:00",
                        [
                            "Blessed are the poor in spirit. Blessed are those who mourn. "
                            "Blessed are the meek. Blessed are the merciful. Blessed are the pure in heart."
                        ],
                        title="The Road to Happiness",
                        speaker="Mike Breaux",
                    )
                index_episode(
                    conn,
                    "wife-blessed",
                    "sermon",
                    "2025-06-01T18:00:00+00:00",
                    ["God blessed my wife and our house, and we are grateful for how blessed this family has been."],
                    title="A Grateful House",
                )
                index_episode(
                    conn,
                    "closing",
                    "sermon",
                    "2025-06-08T18:00:00+00:00",
                    ["We love you and bless you and thank you in Jesus name. Amen. Amen. Amen."],
                    title="A Closing Prayer",
                )
                current = settings(path)
                embedder = HashEmbedder()
                index = VectorIndex()
                named = answer_question(
                    conn,
                    "Josh Howerton date night questions with Jana, how can I bless you",
                    embedder,
                    index,
                    current,
                )
                named_ids = [item["episode_id"] for item in named["citations"]]
                self.assertLess(named_ids.index("building-blocks"), 3)
                self.assertLess(named_ids.index("building-blocks"), named_ids.index("dresses"))
                paraphrased = answer_question(
                    conn,
                    "date night questions ask my wife how can I serve you this week",
                    embedder,
                    index,
                    current,
                )
                paraphrased_ids = [item["episode_id"] for item in paraphrased["citations"]]
                self.assertLess(paraphrased_ids.index("building-blocks"), 3)
                counted = answer_question(
                    conn,
                    "three ways i have blessed you",
                    embedder,
                    index,
                    current,
                )
                counted_ids = [item["episode_id"] for item in counted["citations"]]
                self.assertEqual(counted_ids[0], "building-blocks")
                self.assertNotIn("beatitudes", counted_ids)
                self.assertNotIn("sabbath", counted_ids)
                short = answer_question(conn, "how can I bless you", embedder, index, current)
                short_ids = [item["episode_id"] for item in short["citations"]]
                self.assertLess(short_ids.index("building-blocks"), 3)
                self.assertFalse(any(episode_id.startswith("beatitude") for episode_id in short_ids[:3]))
                self.assertNotIn("closing", short_ids[:3])
                wife = answer_question(conn, "how can I bless my wife", embedder, index, current)
                wife_ids = [item["episode_id"] for item in wife["citations"]]
                self.assertLess(wife_ids.index("building-blocks"), 3)
                self.assertLess(wife_ids.index("building-blocks"), wife_ids.index("wife-blessed"))
            finally:
                conn.close()

    def test_janna_search_finds_each_transcript_spelling(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            try:
                index_episode(
                    conn,
                    "janna",
                    "sermon",
                    "2026-03-01T18:00:00+00:00",
                    ["Janna will leave a blanket warmer on in our house."],
                )
                index_episode(
                    conn,
                    "janet",
                    "live_free",
                    "2026-03-08T18:00:00+00:00",
                    ["What me and Janet are doing started on a blind date."],
                )
                index_episode(
                    conn,
                    "pew",
                    "sermon",
                    "2026-03-15T18:00:00+00:00",
                    ["The blanket on the pew is warm today."],
                )
                result = answer_question(
                    conn,
                    "what did josh say about jana",
                    HashEmbedder(),
                    VectorIndex(),
                    settings(path),
                )
                self.assertEqual({item["episode_id"] for item in result["citations"]}, {"janna", "janet"})
            finally:
                conn.close()

    def test_pastor_paul_search_does_not_match_the_apostle(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            try:
                index_episode(
                    conn,
                    "host",
                    "live_free",
                    "2026-05-01T18:00:00+00:00",
                    ["This shirt from Paul Cunningham says someday I will go to Israel."],
                )
                index_episode(
                    conn,
                    "apostle",
                    "sermon",
                    "2026-05-02T18:00:00+00:00",
                    ["Paul wrote to the churches across Israel and told them to stand firm."],
                )
                result = answer_question(
                    conn,
                    "has pastor paul been to israel",
                    HashEmbedder(),
                    VectorIndex(),
                    settings(path),
                )
                self.assertEqual([item["episode_id"] for item in result["citations"]], ["host"])
            finally:
                conn.close()

    def test_title_finds_an_episode_the_transcript_missed(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            try:
                index_episode(
                    conn,
                    "talarico",
                    "live_free",
                    "2026-09-29T18:00:00+00:00",
                    ["The pastors respond to an undercover video in this conversation today."],
                    title="James Talarico's HERETIC Pastor Exposed in Undercover Video | Live Free with Josh Howerton",
                )
                index_episode(
                    conn,
                    "talarico-abortion",
                    "live_free",
                    "2026-08-01T18:00:00+00:00",
                    ["The pastors respond to claims about abortion in this conversation today."],
                    title="Megachurch Pastor Reacts to James Talarico's INSANE Claims on ABORTION | Live Free with Josh Howerton",
                )
                index_episode(
                    conn,
                    "james",
                    "sermon",
                    "2026-09-20T18:00:00+00:00",
                    ["The book of James is the text of this weekend message today."],
                )
                result = answer_question(conn, "Talarico", HashEmbedder(), VectorIndex(), settings(path))
                self.assertEqual(result["places"], 2)
                self.assertEqual(
                    {item["episode_id"] for item in result["citations"]},
                    {"talarico", "talarico-abortion"},
                )
                both = answer_question(conn, "James Talarico", HashEmbedder(), VectorIndex(), settings(path))
                self.assertEqual(
                    {item["episode_id"] for item in both["citations"]},
                    {"talarico", "talarico-abortion"},
                )
            finally:
                conn.close()

    def test_places_count_chunks_inside_the_scope(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            sermon_chunks = [
                "grace grace grace grace grace grace marks this opening passage today.",
            ] + [
                f"grace shows up again in passage {number} of this sermon today."
                for number in range(2, 10)
            ]
            try:
                index_episode(conn, "sermon-grace", "sermon", "2026-09-27T18:00:00+00:00", sermon_chunks)
                index_episode(
                    conn,
                    "live-grace",
                    "live_free",
                    "2025-03-01T18:00:00+00:00",
                    ["grace in the podcast conversation today about faith."],
                )
                current = settings(path)
                embedder = HashEmbedder()
                index = VectorIndex()
                whole = answer_question(conn, "grace", embedder, index, current, resolve_scope("all", "all"))
                self.assertEqual(whole["places"], 10)
                self.assertEqual(len(whole["citations"]), 8)
                self.assertTrue(whole["has_more"])
                self.assertLess(whole["places"], sermon_chunks[0].count("grace") + 9)
                sermons = answer_question(conn, "grace", embedder, index, current, resolve_scope("sermon", "all"))
                self.assertEqual(sermons["places"], 9)
                self.assertTrue(all(item["show"] == "sermon" for item in sermons["citations"]))
                podcast = answer_question(conn, "grace", embedder, index, current, resolve_scope("live_free", "all"))
                self.assertEqual(podcast["places"], 1)
                self.assertEqual(podcast["citations"][0]["show"], "live_free")
                year = answer_question(conn, "grace", embedder, index, current, resolve_scope("all", "2025"))
                self.assertEqual(year["places"], 1)
                self.assertEqual(year["citations"][0]["episode_id"], "live-grace")
                week = answer_question(
                    conn,
                    "grace",
                    embedder,
                    index,
                    current,
                    resolve_scope("all", "week", now=datetime(2026, 9, 29, tzinfo=timezone.utc)),
                )
                self.assertEqual(week["places"], 9)
                more = answer_question(conn, "grace", embedder, index, current, resolve_scope("all", "all"), offset=8)
                self.assertEqual(len(more["citations"]), 2)
                self.assertFalse(more["has_more"])
                self.assertEqual(more["answer"], "")
                first_ids = {item["segment_id"] for item in whole["citations"]}
                self.assertTrue(first_ids.isdisjoint(item["segment_id"] for item in more["citations"]))
                self.assertEqual(whole["from_year"], 2025)
                self.assertEqual(whole["years"], [2025, 2026])
                with self.assertRaises(ValueError):
                    resolve_scope("both", "all")
            finally:
                conn.close()

    def test_show_filter_indexes_live_free_only(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            drafts = [
                item
                for item in parse_feed(FEED, "sermon", datetime(2025, 1, 1), 900)
                if item.id == "sermon-1"
            ] + [
                item
                for item in parse_feed(FEED, "live_free", datetime(2025, 1, 1), 900)
                if item.id == "live-1"
            ]

            def search(query):
                if "live free" in query.lower():
                    return [
                        VideoHit(
                            "pod",
                            "Does God PREDESTINE Some People to HELL!? | Live Free with Josh Howerton",
                            "Lakepointe Church",
                            5400,
                        )
                    ]
                return [
                    VideoHit("msg", "God and Predestination | Pastor Josh Howerton", "Lakepointe Church", 2500),
                ]

            def transcribe(episode, _settings):
                return "local", [Utterance(1, 30, f"Transcript for {episode['id']} about grace and faith today.", None)]

            try:
                summary = sync_catalog(
                    conn, drafts, settings(path), search, transcribe, HashEmbedder(), show="live_free"
                )
                self.assertEqual(summary["processed"], 1)
                statuses = {
                    row["id"]: row["status"]
                    for row in conn.execute("SELECT id, status FROM episodes")
                }
                self.assertEqual(statuses["live-1"], "indexed")
                self.assertNotEqual(statuses["sermon-1"], "indexed")
            finally:
                conn.close()

    def test_diarized_live_free_names_are_stored(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            drafts = [item for item in parse_feed(FEED, "live_free", datetime(2025, 1, 1), 900) if item.id == "live-1"]

            def search(_query):
                return [
                    VideoHit(
                        "pod",
                        "Does God PREDESTINE Some People to HELL!? | Live Free with Josh Howerton",
                        "Lakepointe Church",
                        5400,
                    )
                ]

            def transcribe(_episode, _settings):
                return "deepgram", [
                    Utterance(1, 8, "I'm Josh Howerton and this is Live Free.", "Speaker 0"),
                    Utterance(9, 40, "Carlos Erazo here. I want to read what Paul wrote about predestination.", "Speaker 1"),
                ]

            try:
                sync_catalog(conn, drafts, settings(path), search, transcribe, HashEmbedder())
                rows = conn.execute(
                    "SELECT speaker, raw_label FROM segments WHERE episode_id = 'live-1' ORDER BY start_sec"
                ).fetchall()
                self.assertEqual(rows[0]["speaker"], "Josh Howerton")
                self.assertEqual(rows[1]["speaker"], "Carlos Erazo")
                changed = relabel(conn, "live-1", "Speaker 1", "Carlos Erazo Jr")
                self.assertEqual(changed, 1)
                renamed = conn.execute("SELECT speaker FROM segments WHERE raw_label = 'Speaker 1'").fetchone()
                self.assertEqual(renamed["speaker"], "Carlos Erazo Jr")
            finally:
                conn.close()

    def test_episode_account_drops_the_promo_tail(self):
        notes = (
            "In this episode the pastors unpack 2 Timothy 4. "
            "This week's giveaway: Comment HAT. Want a Live Free hat of your own? Visit LiveFree.shop"
        )
        self.assertEqual(
            episode_account(notes),
            "In this episode the pastors unpack 2 Timothy 4.",
        )
        self.assertEqual(episode_account("A weekend message."), "A weekend message.")
        self.assertEqual(episode_account(""), "")

    def test_episode_topics_are_the_list_items_only(self):
        notes = """
        <p>A long opening paragraph that is not a topic.</p>
        <ul>
          <li>How to recognize faithful biblical teaching</li>
          <li>What Paul meant by “itching ears”</li>
        </ul>
        <p>This week's giveaway: Comment HAT</p>
        """
        self.assertEqual(
            episode_topics(notes),
            [
                "How to recognize faithful biblical teaching",
                "What Paul meant by “itching ears”",
            ],
        )
        self.assertEqual(episode_topics("No list here."), [])

    def test_youtube_chapters_keep_the_conversation(self):
        notes = """
        In this episode:
        • How to recognize faithful biblical teaching
        00:00:00 - Coming Up...
        00:00:22 - Join Us for Church Online!
        00:01:11 - Introduction
        00:02:35 - Episode Preview: Heresies, 2 Timothy & Babs Miller
        00:03:31 - Baptism Weekend: 800+ Baptisms & Life Change Stories
        00:09:22 - Why Every Revival Follows a New Technology
        00:15:13 - What Didn't Make the Sermon: 2 Timothy 4 & Paul's Final Words
        00:49:29 - Text "Vote" to Mobilize Christians for the Midterms
        01:01:17 - Heresy #1: Prosperity Theology
        01:43:47 - Closing Prayer
        """
        chapters = parse_chapters(notes)
        self.assertEqual(chapters[0], {"title": "Coming Up...", "start_sec": 0})
        self.assertEqual(chapters[-1]["start_sec"], 1 * 3600 + 43 * 60 + 47)
        titles = [chapter["title"] for chapter in topical_chapters(chapters)]
        self.assertEqual(
            titles,
            [
                "Why Every Revival Follows a New Technology",
                "What Didn't Make the Sermon: 2 Timothy 4 & Paul's Final Words",
                "Heresy #1: Prosperity Theology",
            ],
        )

    def test_youtube_chapters_without_a_dash(self):
        notes = """
        00:00:00 Coming Up on Live Free...
        00:00:27 Join Us for Church Online!
        00:01:15 Welcome — Carlos, Paul & David Nasser
        00:08:13 Encounter Night & Giveaway
        00:14:06 "A Call to Die" — 25th Anniversary
        01:05:54 Hard Gearshift: Let's Talk Death Penalty
        """
        chapters = parse_chapters(notes)
        self.assertEqual(chapters[0], {"title": "Coming Up on Live Free...", "start_sec": 0})
        self.assertEqual(chapters[-1]["start_sec"], 1 * 3600 + 5 * 60 + 54)
        titles = [chapter["title"] for chapter in topical_chapters(chapters)]
        self.assertEqual(
            titles,
            [
                '"A Call to Die" — 25th Anniversary',
                "Hard Gearshift: Let's Talk Death Penalty",
            ],
        )

    def test_chapter_fetch_is_only_for_the_recent_week(self):
        now = datetime(2026, 9, 29, tzinfo=timezone.utc)
        self.assertTrue(published_within_days("2026-09-23T10:00:00+00:00", now=now))
        self.assertTrue(published_within_days("2026-09-28T10:00:00+00:00", now=now))
        self.assertFalse(published_within_days("2026-09-21T10:00:00+00:00", now=now))

    def test_schedule_is_due_once_a_day(self):
        now = datetime(2026, 9, 29, tzinfo=timezone.utc)
        self.assertTrue(sync_is_due(None, 24, now))
        recent = (now - timedelta(hours=2)).isoformat()
        self.assertFalse(sync_is_due(recent, 24, now))
        stale = (now - timedelta(hours=25)).isoformat()
        self.assertTrue(sync_is_due(stale, 24, now))

    def test_relative_time_windows(self):
        now = datetime(2026, 9, 29, tzinfo=timezone.utc)
        three_weeks = resolve_scope("all", "3w", now=now)
        self.assertEqual(three_weeks.start[:10], "2026-09-08")
        self.assertIsNone(three_weeks.end)
        two_months = resolve_scope("sermon", "2m", now=now)
        self.assertEqual(two_months.show, "sermon")
        self.assertEqual(two_months.start[:10], "2026-07-29")
        january = resolve_scope("all", "1m", now=datetime(2026, 3, 31, tzinfo=timezone.utc))
        self.assertEqual(january.start[:10], "2026-02-28")
        with self.assertRaises(ValueError):
            resolve_scope("all", "0w")
        with self.assertRaises(ValueError):
            resolve_scope("all", "2d")


    def test_catalog_lists_indexed_episodes_newest_first(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "lp.sqlite"
            conn = connect(path)
            try:
                index_episode(conn, "old-sermon", "sermon", "2026-01-01T00:00:00+00:00", ["A sermon about grace."], title="Grace")
                index_episode(conn, "new-live", "live_free", "2026-06-01T00:00:00+00:00", ["A conversation about grace."], title="Grace again")
                index_episode(conn, "mid", "sermon", "2026-03-01T00:00:00+00:00", ["Another weekend message."], title="A short one")
                upsert_episode(
                    conn,
                    EpisodeDraft(
                        id="pending",
                        show="sermon",
                        title="Not ready",
                        description="",
                        published_at="2026-08-01T00:00:00+00:00",
                        duration_sec=1800,
                        audio_url="https://example.com/audio.mp3",
                        preacher=None,
                        participants=(),
                    ),
                    "2026-08-01T00:00:00+00:00",
                )
                page = list_catalog(conn)
                sermons = list_catalog(conn, show="sermon")
                titled = list_catalog(conn, sort="title")
                self.assertEqual([item["id"] for item in page["episodes"]], ["new-live", "mid", "old-sermon"])
                self.assertEqual(page["total"], 3)
                self.assertEqual(page["sort"], "newest")
                self.assertEqual([item["id"] for item in sermons["episodes"]], ["mid", "old-sermon"])
                self.assertEqual(titled["episodes"][0]["title"], "A short one")
                self.assertEqual(list_catalog(conn, limit=25, page=2)["episodes"], [])
                with self.assertRaises(ValueError):
                    list_catalog(conn, show="podcast")
            finally:
                conn.close()


class SummaryTests(unittest.TestCase):
    def test_claude_summarizes_only_the_passages_it_is_given(self):
        citation = Citation(
            segment_id=1,
            speaker="Josh Howerton",
            raw_label=None,
            text="Predestination is about God's choice.",
            episode_id="sermon-1",
            episode_title="God and Predestination",
            show="sermon",
            published_at="2026-09-27T00:00:00+00:00",
            start_sec=90,
            end_sec=120,
            youtube_url="https://www.youtube.com/watch?v=msg&t=90",
            timestamp="1:30",
            participants=[],
        )
        current = replace(
            settings(Path("unused")),
            anthropic_api_key="test-key",
            chat_model="claude-haiku-4-5-20251001",
        )
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {
                        "content": [{"type": "text", "text": "Josh says it is God's choice, at 1:30."}],
                        "usage": {"input_tokens": 1000, "output_tokens": 200},
                    }
                ).encode()

        def fake_urlopen(request, timeout=60):
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data.decode())
            captured["key"] = request.get_header("X-api-key")
            return Response()

        with patch("app.answer.urllib.request.urlopen", fake_urlopen):
            text = _model_answer("What do they say about predestination?", [citation], current)
            skipped = _model_answer("What do they say about predestination?", [citation], settings(Path("unused")))

        self.assertEqual(captured["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(captured["body"]["model"], "claude-haiku-4-5-20251001")
        self.assertLessEqual(captured["body"]["max_tokens"], 280)
        self.assertEqual(captured["key"], "test-key")
        user_text = captured["body"]["messages"][0]["content"]
        self.assertIn("Predestination is about God's choice.", user_text)
        self.assertIn("1:30", user_text)
        self.assertIn("speaker's voice", captured["body"]["system"])
        self.assertIn("not Scripture", captured["body"]["system"])
        self.assertIn("say the speaker", captured["body"]["system"])
        self.assertIn("Paul Cunningham", captured["body"]["system"])
        self.assertIn("Trinity is their production assistant", captured["body"]["system"])
        self.assertIn("Never mention excerpts", captured["body"]["system"])
        self.assertIn("always says Janna", captured["body"]["system"])
        self.assertEqual(text.text, "Josh says it is God's choice, at 1:30.")
        self.assertEqual(text.input_tokens, 1000)
        self.assertEqual(text.output_tokens, 200)
        self.assertEqual(text.cost_usd, 0.002)
        self.assertIsNone(skipped)

    def _citation(self, text: str) -> Citation:
        return Citation(
            segment_id=2,
            speaker="Josh Howerton",
            raw_label=None,
            text=text,
            episode_id="sermon-2",
            episode_title="Fight The Good Fight",
            show="sermon",
            published_at="2026-09-20T00:00:00+00:00",
            start_sec=1577,
            end_sec=1600,
            youtube_url="https://www.youtube.com/watch?v=msg&t=1577",
            timestamp="26:17",
            participants=[],
        )

    def test_a_quoted_paraphrase_stays_in_the_preachers_voice(self):
        quote = "I will now show you how a Christian man dies"
        citation = self._citation(
            "Paul is saying, I will now show you how a Christian man dies. Come quickly."
        )
        kept = (
            'At 26:17 Josh Howerton paraphrases Paul as '
            f'"{quote}".'
        )
        self.assertEqual(_summary_problems(kept, [citation]), [])
        misread = (
            "In 2 Timothy chapter 4, Paul tells Timothy to come quickly, "
            f'saying "{quote}" (26:17).'
        )
        problems = _summary_problems(misread, [citation])
        self.assertTrue(any("Josh Howerton" in problem for problem in problems))

    def test_pastor_paul_wearing_a_shirt_is_not_the_apostle_speaking(self):
        quote = "someday I will go to Israel"
        citation = Citation(
            segment_id=3,
            speaker=None,
            raw_label=None,
            text=f"This shirt from Paul that says {quote}. If Paul Cunningham can actually sign it.",
            episode_id="live-9",
            episode_title='You\'ve Been LIED TO About Trump\'s POLICIES | Live Free with Josh Howerton',
            show="live_free",
            published_at="2026-05-01T00:00:00+00:00",
            start_sec=794,
            end_sec=820,
            youtube_url="https://www.youtube.com/watch?v=pod&t=794",
            timestamp="13:14",
            participants=["Josh Howerton", "Carlos Erazo", "Paul Cunningham"],
        )
        summary = (
            "In another episode at 13:14, Paul was wearing a shirt that said "
            f'"{quote}," but this was before his trip.'
        )
        self.assertEqual(_summary_problems(summary, [citation]), [])
        named = f'At 13:14 Pastor Paul Cunningham was wearing a shirt that said "{quote}."'
        self.assertEqual(_summary_problems(named, [citation]), [])
        said = f'At 13:14 Paul said "{quote}," but this was before his trip.'
        self.assertEqual(_summary_problems(said, [citation]), [])

    def test_an_unlabeled_caption_says_the_speaker(self):
        quote = "I will now show you how a Christian man dies"
        citation = replace(
            self._citation(f"He is saying, {quote}."),
            speaker=None,
            show="live_free",
            episode_title="You've Been LIED TO About Trump's POLICIES | Live Free with Josh Howerton",
            participants=["Josh Howerton", "Carlos Erazo", "Paul Cunningham"],
        )
        problems = _summary_problems(f'Paul said "{quote}" at 26:17.', [citation])
        self.assertTrue(any("the speaker" in problem for problem in problems))
        self.assertFalse(any("LIED" in problem or "Josh Howerton" in problem for problem in problems))
        kept = f'At 26:17 the speaker paraphrases Paul as "{quote}".'
        self.assertEqual(_summary_problems(kept, [citation]), [])

    def test_a_copied_quotation_survives_caption_noise_and_a_title(self):
        quote = "I will now show you how a Christian man dies"
        noisy = self._citation("Paul is saying, I will now uh show you how a Christian man dies.")
        self.assertEqual(
            _summary_problems(f'At 26:17 Josh Howerton says "{quote}".', [noisy]),
            [],
        )
        contracted = self._citation("What are three ways Im blessing you right now, friend?")
        self.assertEqual(
            _summary_problems(
                'At 26:17 Josh asks, "What are three ways I\'m blessing you right now, friend?"',
                [contracted],
            ),
            [],
        )
        spaced = self._citation("What are three ways I m blessing you right now, friend?")
        self.assertEqual(
            _summary_problems(
                'At 26:17 Josh asks, "What are three ways I\'m blessing you right now, friend?"',
                [spaced],
            ),
            [],
        )
        wife = self._citation("Me and Janet got this little thing on date night together.")
        self.assertEqual(
            _summary_problems(
                'At 26:17 Josh said "Me and Janna got this little thing on date night together."',
                [wife],
            ),
            [],
        )
        self.assertEqual(
            canon_janna("Josh said 'Me and Janet got this little thing tonight.'"),
            "Josh said 'Me and Janet got this little thing tonight.'",
        )
        skipped = self._citation("I will now show you how a Christian man dies. Come quickly.")
        self.assertEqual(
            _summary_problems(
                'At 26:17 Josh Howerton says "I will now ... a Christian man dies".',
                [skipped],
            ),
            [],
        )
        self.assertTrue(
            _summary_problems(
                'At 26:17 Josh Howerton says "I will show a man dies".',
                [skipped],
            )
        )
        first = self._citation("I will now show you how")
        second = replace(first, segment_id=9, start_sec=first.start_sec + 30, text="a Christian man dies. Come quickly.")
        other = replace(
            first,
            segment_id=10,
            episode_id="other-episode",
            start_sec=5,
            text="A different episode says nothing like that phrase today.",
        )
        self.assertEqual(
            _summary_problems(
                f'At 26:17 Josh Howerton says "{quote}".',
                [other, second, first],
            ),
            [],
        )
        titled = self._citation("The conversation never uses the episode name.")
        self.assertEqual(
            _summary_problems(
                'At 26:17 Josh Howerton talks through "Fight The Good Fight".',
                [titled],
            ),
            [],
        )
        hell = replace(
            titled,
            episode_title="What Jesus REALLY Said About Hell | Investigating Jesus | Pastor Josh Howerton",
            text="Satan is a real person, and Jesus talked about him.",
        )
        self.assertEqual(
            _summary_problems(
                'At 26:17 Josh Howerton discusses this in "What Jesus REALLY Said About Hell".',
                [hell],
            ),
            [],
        )

    def test_a_quotation_missing_from_the_excerpts_is_rejected(self):
        citation = self._citation("Paul asks Timothy to come to him soon.")
        missing = 'Paul said "I will now show you how a Christian man dies" at 26:17.'
        problems = _summary_problems(missing, [citation])
        self.assertTrue(any("not in the excerpts" in problem for problem in problems))

    def test_a_biblical_voice_has_to_be_called_the_preachers_wording(self):
        quote = "I will now show you how a Christian man dies"
        citation = self._citation(f"Paul is saying, {quote}.")
        named_only = f'At 26:17 Josh Howerton says Paul said "{quote}".'
        problems = _summary_problems(named_only, [citation])
        self.assertTrue(any("not Scripture" in problem for problem in problems))

    def test_a_copied_line_that_says_the_bible_says_stays_a_quotation(self):
        line = "the Bible says salvation belongs to the Lord"
        genuine = (
            "A genuine, and this is the keyword, genuine Christian. "
            "Can not lose their salvation, because the same grace that saves us also changes and sustains us."
        )
        first = replace(
            self._citation(genuine),
            speaker=None,
            show="live_free",
            episode_title="Can a Christian LOSE Their Salvation? | Live Free with Josh Howerton",
            timestamp="42:03",
            start_sec=2524,
        )
        second = replace(
            first,
            segment_id=9,
            episode_id="still-saved",
            episode_title="Struggling With Sin, Am I Still Saved? | Live Free With Josh Howerton",
            timestamp="44:01",
            start_sec=2641,
            text=(
                "I think that's the wrong question because the Bible says salvation belongs to the Lord. "
                "So the question isn't can a Christian lose their salvation?"
            ),
        )
        summary = (
            'At 42:03, Howerton states in his wording that "a genuine, and this is the keyword, '
            'genuine Christian, can not lose their salvation, because the same grace that saves us '
            'also changes and sustains us." He reframes the question at 44:01, saying in his wording '
            f'that "{line}."'
        )
        self.assertEqual(_summary_problems(summary, [first, second]), [])
        claimed = 'At 44:01 the Bible says "salvation belongs to the Lord."'
        self.assertTrue(any("the speaker" in problem for problem in _summary_problems(claimed, [second])))

    def test_copied_words_stay_quoted_when_commentary_was_inside_the_marks(self):
        citation = self._citation(
            "Like be the guy that says, let's go to church. Let's pray before the meal. "
            "So you be the lead repentor."
        )
        messy = (
            'At 58:31 Josh Howerton says "be the guy that says, let\'s go to church or let\'s pray before the meal. '
            'He also emphasized being the lead repentor in your home."'
        )
        problems = _summary_problems(messy, [citation])
        self.assertTrue(any("copied words" in problem for problem in problems))
        self.assertFalse(any("not in the excerpts" in problem for problem in problems))
        current = replace(
            settings(Path("unused")),
            anthropic_api_key="test-key",
            chat_model="claude-haiku-4-5-20251001",
        )

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {"content": [{"type": "text", "text": messy}], "usage": {"input_tokens": 20, "output_tokens": 20}}
                ).encode()

        with patch("app.answer.urllib.request.urlopen", lambda request, timeout=60: Response()):
            result = _model_answer("How does a man lead a family?", [citation], current)

        self.assertIsNone(result.drop_reason)
        self.assertIn('"be the guy that says, let\'s go to church"', result.text)
        self.assertIn('"let\'s pray before the meal."', result.text)
        self.assertIn("He also emphasized being the lead repentor", result.text)
        self.assertTrue(all("emphasized" not in quote for quote in _quotations(result.text)))

    def test_a_clipped_contraction_is_not_quoted_as_the_shorter_word(self):
        citation = replace(
            self._citation(
                "A Christian can't lose their salvation, but a person can't lose their salvation, "
                "but they can fake it."
            ),
            speaker=None,
            show="live_free",
            episode_title="Struggling With Sin, Am I Still Saved? | Live Free With Josh Howerton",
            timestamp="28:20",
            start_sec=1700,
        )
        messy = (
            'At 28:20 the speaker says "A Christian can\'t lose their salvation, but a person can fake it."'
        )
        current = replace(
            settings(Path("unused")),
            anthropic_api_key="test-key",
            chat_model="claude-haiku-4-5-20251001",
        )

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {"content": [{"type": "text", "text": messy}], "usage": {"input_tokens": 20, "output_tokens": 20}}
                ).encode()

        with patch("app.answer.urllib.request.urlopen", lambda request, timeout=60: Response()):
            result = _model_answer("can i lose my salvation", [citation], current)

        self.assertIsNone(result.drop_reason)
        self.assertIn("can't lose their salvation, but a person", result.text)
        self.assertTrue(all(not quote.endswith(" can") for quote in _quotations(result.text)))
        exact = (
            'At 28:20 the speaker says "A Christian can\'t lose their salvation, but a person '
            'can\'t lose their salvation, but they can fake it."'
        )
        self.assertEqual(_summary_problems(exact, [citation]), [])

    def test_summary_is_rewritten_when_a_paraphrase_is_given_to_paul(self):
        quote = "I will now show you how a Christian man dies"
        citation = self._citation(f"He is saying, {quote}.")
        current = replace(
            settings(Path("unused")),
            anthropic_api_key="test-key",
            chat_model="claude-haiku-4-5-20251001",
        )
        bad = f'In 2 Timothy chapter 4, Paul tells Timothy to come quickly, saying "{quote}" (26:17).'
        good = f'At 26:17 Josh Howerton paraphrases Paul as "{quote}".'
        replies = iter(
            [
                {"content": [{"type": "text", "text": bad}], "usage": {"input_tokens": 100, "output_tokens": 40}},
                {"content": [{"type": "text", "text": good}], "usage": {"input_tokens": 50, "output_tokens": 30}},
            ]
        )
        calls = []

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(self.body).encode()

        def fake_urlopen(request, timeout=60):
            calls.append(json.loads(request.data.decode()))
            return Response(next(replies))

        with patch("app.answer.urllib.request.urlopen", fake_urlopen):
            result = _model_answer("What does the sermon say about 2 Timothy?", [citation], current)

        self.assertEqual(len(calls), 2)
        self.assertIn("Josh Howerton", calls[1]["messages"][2]["content"])
        self.assertEqual(result.text, good)
        self.assertEqual(result.input_tokens, 150)
        self.assertEqual(result.output_tokens, 70)

    def test_summary_is_dropped_when_the_rewrite_still_misquotes(self):
        citation = self._citation("Paul asks Timothy to come to him soon.")
        current = replace(
            settings(Path("unused")),
            anthropic_api_key="test-key",
            chat_model="claude-haiku-4-5-20251001",
        )
        replies = iter(
            [
                {
                    "content": [{"type": "text", "text": 'Paul said "this line is not in the sermon at all."'}],
                    "usage": {"input_tokens": 10, "output_tokens": 10},
                },
                {
                    "content": [{"type": "text", "text": 'Paul said "this other line is also invented here."'}],
                    "usage": {"input_tokens": 10, "output_tokens": 10},
                },
            ]
        )

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(self.body).encode()

        def fake_urlopen(request, timeout=60):
            return Response(next(replies))

        with patch("app.answer.urllib.request.urlopen", fake_urlopen):
            result = _model_answer("What does the sermon say about 2 Timothy?", [citation], current)

        self.assertEqual(result.text, "")
        self.assertIn("not in the excerpts", result.drop_reason)
        self.assertEqual(result.input_tokens, 20)

    def test_summary_names_janna_and_does_not_talk_about_the_prompt(self):
        self.assertEqual(canon_janna("Josh and Janet went with Jana."), "Josh and Janna went with Janna.")
        self.assertEqual(canon_janna('He said "Janet" and then talked about Jana.'), 'He said "Janet" and then talked about Janna.')
        self.assertEqual(expand_short_query("how can I bless you", settings(Path("unused"))), [])
        self.assertEqual(
            _parse_expansions(
                "how can I bless my wife",
                "1. date night question to ask my spouse how I can bless them more\n"
                "how can I bless my wife\n"
                "- what are three ways I'm blessing you right now\n",
            ),
            [
                "date night question to ask my spouse how I can bless them more",
                "what are three ways I'm blessing you right now",
            ],
        )
        citation = self._citation(
            "What are three ways I'm blessing you right now? What's one way I could bless you more?"
        )
        self.assertTrue(
            _summary_problems(
                "The excerpts provided do not contain that question, but Josh tells Janet to ask it.",
                [citation],
            )
        )
        current = replace(
            settings(Path("unused")),
            anthropic_api_key="test-key",
            chat_model="claude-haiku-4-5-20251001",
        )

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": "At 26:17 Josh tells Janet the date-night question: three ways he is blessing her.",
                            }
                        ],
                        "usage": {"input_tokens": 20, "output_tokens": 20},
                    }
                ).encode()

        with patch("app.answer.urllib.request.urlopen", lambda request, timeout=60: Response()):
            result = _model_answer("how can I bless my wife", [citation], current)
        self.assertIn("Janna", result.text)
        self.assertNotIn("Janet", result.text)
        self.assertNotIn("excerpt", result.text.casefold())


OLD_LOG = """
CREATE TABLE searches (
  id INTEGER PRIMARY KEY,
  asked_at TEXT NOT NULL,
  question TEXT NOT NULL,
  show TEXT NOT NULL,
  time_scope TEXT NOT NULL,
  places INTEGER NOT NULL,
  answer_mode TEXT NOT NULL,
  input_tokens INTEGER,
  output_tokens INTEGER,
  cost_usd REAL
);
CREATE TABLE link_clicks (
  id INTEGER PRIMARY KEY,
  clicked_at TEXT NOT NULL,
  url TEXT NOT NULL,
  label TEXT NOT NULL,
  source TEXT NOT NULL,
  question TEXT NOT NULL
);
"""


class ActivityLogTests(unittest.TestCase):
    def test_log_moves_out_of_the_catalog_once(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "lp.sqlite"
            activity_path = root / "activity.sqlite"
            catalog = connect(catalog_path)
            catalog.executescript(OLD_LOG)
            catalog.execute(
                """
                INSERT INTO searches (
                  id, asked_at, question, show, time_scope, places, answer_mode,
                  input_tokens, output_tokens, cost_usd
                ) VALUES (3, '2026-10-01T00:00:00+00:00', 'What is grace?', 'all', 'all', 4, 'extractive', 10, 20, 0.001)
                """
            )
            catalog.execute(
                """
                INSERT INTO link_clicks (id, clicked_at, url, label, source, question)
                VALUES (8, '2026-10-01T00:00:00+00:00', 'https://www.youtube.com/watch?v=abc', '12:00', 'source', 'What is grace?')
                """
            )
            catalog.commit()
            activity = connect_activity(activity_path)
            first = migrate_activity(catalog, activity)
            second = migrate_activity(catalog, activity)
            overview = admin_overview(activity)
            catalog.close()
            activity.close()

            self.assertEqual(first, {"searches": 1, "link_clicks": 1})
            self.assertEqual(second, {"searches": 0, "link_clicks": 0})
            self.assertEqual(overview["searches"], 1)
            self.assertEqual(overview["clicks"], 1)
            self.assertEqual(overview["recent_searches"][0]["question"], "What is grace?")

    def test_new_records_stay_in_the_activity_file(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = connect(root / "lp.sqlite")
            activity = connect_activity(root / "activity.sqlite")
            record_search(activity, "2026-10-03T00:00:00+00:00", "Who is Timothy?", "sermon", "all", 2, "extractive", None, None, None)
            record_click(activity, "2026-10-03T00:00:00+00:00", "https://youtu.be/abc", "0:10", "summary", "Who is Timothy?")
            names = {row["name"] for row in catalog.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            overview = admin_overview(activity)
            catalog.close()
            activity.close()

            self.assertNotIn("searches", names)
            self.assertNotIn("link_clicks", names)
            self.assertEqual(overview["searches"], 1)
            self.assertEqual(overview["clicks"], 1)
            self.assertEqual(overview["dropped"], 0)

    def test_agent_usage_is_counts_only_for_the_window(self):
        with TemporaryDirectory() as tmp:
            activity = connect_activity(Path(tmp) / "activity.sqlite")
            now = datetime.now(timezone.utc)
            recent = (now - timedelta(days=1)).isoformat()
            old = (now - timedelta(days=30)).isoformat()
            record_search(
                activity,
                recent,
                "What is grace?",
                "all",
                "all",
                3,
                "model",
                100,
                50,
                0.012345,
            )
            record_search(
                activity,
                old,
                "Old question",
                "all",
                "all",
                1,
                "model",
                10,
                5,
                0.99,
            )
            record_click(activity, recent, "https://youtu.be/abc", "0:10", "summary", "What is grace?")
            record_click(activity, old, "https://youtu.be/old", "1:00", "source", "Old question")
            glance = agent_usage(activity, window_days=7)
            activity.close()

            self.assertEqual(glance["searches_7d"], 1)
            self.assertEqual(glance["clicks_7d"], 1)
            self.assertEqual(glance["spend_usd_7d"], 0.012345)
            self.assertNotIn("question", glance)
            self.assertNotIn("recent_searches", glance)

    def test_a_dropped_summary_is_listed_with_its_reason(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "activity.sqlite"
            raw = sqlite3.connect(legacy)
            raw.execute(
                """
                CREATE TABLE searches (
                  id INTEGER PRIMARY KEY,
                  asked_at TEXT NOT NULL,
                  question TEXT NOT NULL,
                  show TEXT NOT NULL,
                  time_scope TEXT NOT NULL,
                  places INTEGER NOT NULL,
                  answer_mode TEXT NOT NULL,
                  input_tokens INTEGER,
                  output_tokens INTEGER,
                  cost_usd REAL
                )
                """
            )
            raw.commit()
            raw.close()
            activity = connect_activity(legacy)
            record_search(
                activity,
                "2026-10-03T00:00:00+00:00",
                "suicide",
                "all",
                "all",
                35,
                "dropped",
                12,
                0,
                0.000012,
                "The quotation \"this line\" is not in the excerpts.",
            )
            record_search(
                activity,
                "2026-10-03T00:01:00+00:00",
                "grace",
                "all",
                "all",
                4,
                "model",
                10,
                20,
                0.001,
            )
            overview = admin_overview(activity)
            columns = {row["name"] for row in activity.execute("PRAGMA table_info(searches)")}
            activity.close()

            self.assertIn("drop_reason", columns)
            self.assertEqual(overview["dropped"], 1)
            self.assertEqual(overview["searches"], 2)
            self.assertEqual(overview["search_page"], 1)
            self.assertEqual(overview["search_limit"], 50)
            self.assertEqual(overview["dropped_summaries"][0]["question"], "suicide")
            self.assertIn("not in the excerpts", overview["dropped_summaries"][0]["drop_reason"])

    def test_searches_page_newest_first(self):
        with TemporaryDirectory() as tmp:
            activity = connect_activity(Path(tmp) / "activity.sqlite")
            for index in range(51):
                record_search(
                    activity,
                    f"2026-10-03T00:{index:02d}:00+00:00",
                    f"Question {index}",
                    "all",
                    "all",
                    1,
                    "extractive",
                    None,
                    None,
                    None,
                )
            first = admin_overview(activity, search_page=1, search_limit=50)
            second = admin_overview(activity, search_page=2, search_limit=50)
            with self.assertRaises(ValueError):
                admin_overview(activity, search_limit=10)
            activity.close()

            self.assertEqual(first["searches"], 51)
            self.assertEqual(first["search_pages"], 2)
            self.assertEqual(len(first["recent_searches"]), 50)
            self.assertEqual(first["recent_searches"][0]["question"], "Question 50")
            self.assertEqual(len(second["recent_searches"]), 1)
            self.assertEqual(second["recent_searches"][0]["question"], "Question 0")
            self.assertIsNone(first["recent_searches"][0]["share_path"])
            self.assertIsNone(first["recent_searches"][0]["answer_path"])

    def test_a_saved_answer_can_be_shared(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = connect(root / "lp.sqlite")
            activity = connect_activity(root / "activity.sqlite")
            index_episode(catalog, "sermon-a", "sermon", "2026-01-04T00:00:00+00:00", ["Grace is a gift."])
            index_episode(catalog, "sermon-b", "sermon", "2026-02-04T00:00:00+00:00", ["A different sermon."])
            set_episode_state(catalog, "sermon-a", youtube_id="aaaaaaaaaaa")
            set_episode_state(catalog, "sermon-b", youtube_id="bbbbbbbbbbb")
            segment_a = catalog.execute("SELECT id FROM segments WHERE episode_id = 'sermon-a'").fetchone()["id"]
            segment_b = catalog.execute("SELECT id FROM segments WHERE episode_id = 'sermon-b'").fetchone()["id"]
            search_id = record_search(
                activity,
                "2026-10-04T00:00:00+00:00",
                "What is grace?",
                "sermon",
                "2026",
                2,
                "model",
                10,
                20,
                0.001,
                None,
                "Josh Howerton calls grace a gift at 0:00.",
                [
                    {"segment_id": segment_a, "episode_id": "sermon-a", "timestamp": "0:00"},
                    {"segment_id": segment_b, "episode_id": "sermon-a", "timestamp": "2:00"},
                    {"segment_id": 999999, "episode_id": "missing-episode", "timestamp": "3:00"},
                ],
            )
            saved = get_search(activity, search_id)
            before = admin_overview(activity)["recent_searches"][0]
            self.assertIsNone(before["share_path"])
            self.assertEqual(before["answer_path"], f"/a/{search_id}")
            self.assertIsNone(saved["share_token"])
            token = ensure_share_token(activity, search_id)
            self.assertEqual(ensure_share_token(activity, search_id), token)
            overview = admin_overview(activity)
            intact = resolve_saved_sources(
                catalog,
                json.loads(saved["sources_json"]),
            )
            catalog.execute("DELETE FROM segments WHERE id = ?", (segment_a,))
            catalog.commit()
            broken = resolve_saved_sources(catalog, json.loads(saved["sources_json"]))
            catalog.close()
            activity.close()

            self.assertEqual(overview["recent_searches"][0]["share_path"], f"/a/{token}")
            self.assertEqual(overview["recent_searches"][0]["answer_path"], f"/a/{search_id}")
            self.assertNotEqual(token, str(search_id))
            self.assertEqual(saved["answer"], "Josh Howerton calls grace a gift at 0:00.")
            self.assertEqual(intact[0].text, "Grace is a gift.")
            self.assertFalse(intact[0].relocated)
            self.assertEqual(intact[1].episode_id, "sermon-a")
            self.assertTrue(intact[1].relocated)
            self.assertEqual(intact[1].youtube_url, "https://www.youtube.com/watch?v=aaaaaaaaaaa")
            self.assertEqual(intact[1].timestamp, "2:00")
            self.assertEqual(len(intact), 2)
            self.assertEqual(broken[0].text, MISSING_PASSAGE)
            self.assertTrue(broken[0].relocated)
            self.assertEqual(broken[0].youtube_url, "https://www.youtube.com/watch?v=aaaaaaaaaaa")
            self.assertEqual(broken[0].timestamp, "0:00")

    def test_search_export_and_clear_leave_clicks(self):
        with TemporaryDirectory() as tmp:
            activity = connect_activity(Path(tmp) / "activity.sqlite")
            record_search(
                activity,
                "2026-10-03T00:00:00+00:00",
                'What is "grace", really?',
                "all",
                "all",
                4,
                "model",
                10,
                2,
                0.001,
            )
            record_click(
                activity,
                "2026-10-03T00:00:00+00:00",
                "https://www.youtube.com/watch?v=abc",
                "1:00",
                "source",
                "What is grace?",
            )
            exported = searches_csv(activity)
            removed = clear_searches(activity)
            overview = admin_overview(activity)
            activity.close()

            self.assertIn('"What is ""grace"", really?"', exported)
            self.assertIn("Summary", exported)
            self.assertEqual(removed, 1)
            self.assertEqual(overview["searches"], 0)
            self.assertEqual(overview["clicks"], 1)

    def test_staged_catalog_replaces_episodes_and_keeps_the_log(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "lp.sqlite"
            incoming_path = root / "lp.sqlite.incoming"
            activity_path = root / "activity.sqlite"
            current = connect(catalog_path)
            current.executescript(OLD_LOG)
            current.execute(
                """
                INSERT INTO searches (
                  id, asked_at, question, show, time_scope, places, answer_mode,
                  input_tokens, output_tokens, cost_usd
                ) VALUES (1, '2026-10-01T00:00:00+00:00', 'Keep this search', 'all', 'all', 1, 'extractive', 1, 1, 0)
                """
            )
            current.execute(
                """
                INSERT INTO episodes (
                  id, show, title, description, published_at, duration_sec, audio_url,
                  participants_json, status, updated_at
                ) VALUES ('old', 'sermon', 'Old', '', '2026-01-01T00:00:00+00:00', 1800, 'https://example.com/old.mp3', '[]', 'indexed', '2026-01-01T00:00:00+00:00')
                """
            )
            current.commit()
            current.close()
            incoming = connect(incoming_path)
            incoming.execute(
                """
                INSERT INTO episodes (
                  id, show, title, description, published_at, duration_sec, audio_url,
                  participants_json, status, updated_at
                ) VALUES ('new', 'sermon', 'New', '', '2026-02-01T00:00:00+00:00', 1800, 'https://example.com/new.mp3', '[]', 'indexed', '2026-02-01T00:00:00+00:00')
                """
            )
            incoming.commit()
            incoming.close()

            ready = prepare_catalog(catalog_path, activity_path)
            catalog = connect(catalog_path)
            activity = connect_activity(activity_path)
            episode_ids = [row["id"] for row in catalog.execute("SELECT id FROM episodes")]
            questions = [row["question"] for row in activity.execute("SELECT question FROM searches")]
            catalog.close()
            activity.close()

            self.assertEqual(ready["catalog"], "swapped")
            self.assertEqual(ready["copied"], {"searches": 1, "link_clicks": 0})
            self.assertEqual(episode_ids, ["new"])
            self.assertEqual(questions, ["Keep this search"])
            self.assertTrue((root / "lp.sqlite.previous").is_file())
            self.assertFalse(incoming_path.exists())


class ApiKeyTests(unittest.TestCase):
    def _client(self, root: Path, **env: str):
        import os

        from fastapi.testclient import TestClient

        from app.api import app

        keys = (
            "DATABASE_PATH",
            "ACTIVITY_PATH",
            "ACCESS_CODE",
            "ADMIN_PW",
            "AGENT_KEY",
            "PARTNER_KEY",
            "PARTNER_ASKS_PER_HOUR",
            "LP_SCHEDULER",
        )
        previous = {key: os.environ.get(key) for key in keys}
        os.environ["DATABASE_PATH"] = str(root / "lp.sqlite")
        os.environ["ACTIVITY_PATH"] = str(root / "activity.sqlite")
        os.environ["LP_SCHEDULER"] = "0"
        os.environ["ACCESS_CODE"] = "site-code"
        os.environ["ADMIN_PW"] = ""
        os.environ["AGENT_KEY"] = ""
        os.environ["PARTNER_KEY"] = ""
        os.environ["PARTNER_ASKS_PER_HOUR"] = "60"
        for key, value in env.items():
            os.environ[key] = value
        return previous, TestClient(app), app

    def _restore(self, previous: dict[str, str | None]) -> None:
        import os

        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_keys_are_closed_until_configured(self):
        with TemporaryDirectory() as tmp:
            previous, client, _app = self._client(Path(tmp))
            try:
                with client:
                    self.assertEqual(client.get("/api/agent/recent").status_code, 404)
                    self.assertEqual(client.post("/api/partner/ask", json={"question": "hope"}).status_code, 404)
            finally:
                self._restore(previous)

    def test_each_key_opens_only_its_own_routes(self):
        from datetime import datetime, timezone

        from app.api import app

        with TemporaryDirectory() as tmp:
            previous, client, _app = self._client(
                Path(tmp),
                AGENT_KEY="agent-secret",
                PARTNER_KEY="partner-secret",
                PARTNER_ASKS_PER_HOUR="1",
            )
            try:
                with client:
                    agent = {"Authorization": "Bearer agent-secret"}
                    partner = {"Authorization": "Bearer partner-secret"}
                    published = datetime.now(timezone.utc).isoformat()
                    app.state.conn.execute(
                        """
                        INSERT INTO episodes (
                          id, show, title, description, published_at, duration_sec, audio_url,
                          participants_json, youtube_id, status, updated_at
                        ) VALUES (?, 'sermon', 'This week', '', ?, 1800, 'https://example.com/a.mp3', '[]', 'abc123', 'indexed', ?)
                        """,
                        ("ep-1", published, published),
                    )
                    app.state.conn.execute(
                        """
                        INSERT INTO segments (episode_id, speaker, start_sec, end_sec, text)
                        VALUES ('ep-1', 'Josh Howerton', 12.4, 20, 'The ark was built for a family.')
                        """
                    )
                    app.state.conn.commit()

                    opened = client.post("/api/session", json={"code": "site-code"})
                    self.assertEqual(opened.status_code, 200)

                    self.assertEqual(client.get("/api/recent").status_code, 200)
                    transcript = client.get("/api/episodes/ep-1/transcript")
                    self.assertEqual(transcript.status_code, 200)
                    self.assertEqual(transcript.json()["segments"][0]["timestamp"], "0:12")
                    self.assertNotIn("youtube_id", transcript.json())
                    self.assertEqual(client.get("/api/agent/recent").status_code, 401)
                    self.assertEqual(client.post("/api/partner/ask", json={"question": "hope"}).status_code, 401)
                    self.assertEqual(client.post("/api/sync").status_code, 401)
                    client.cookies.clear()

                    recent = client.get("/api/agent/recent", headers=agent)
                    self.assertEqual(recent.status_code, 200)
                    self.assertEqual(recent.json()["episodes"][0]["id"], "ep-1")
                    self.assertEqual(
                        recent.json()["episodes"][0]["transcript_url"],
                        "/api/agent/episodes/ep-1/transcript",
                    )
                    spoken = client.get("/api/agent/episodes/ep-1/transcript?format=text", headers=agent)
                    self.assertEqual(spoken.status_code, 200)
                    self.assertIn("[0:12] Josh Howerton: The ark was built for a family.", spoken.text)
                    self.assertEqual(
                        client.get("/api/agent/episodes/ep-1/transcript?format=text", headers=partner).status_code,
                        401,
                    )
                    self.assertEqual(client.get("/api/episodes/ep-1/transcript", headers=agent).status_code, 401)
                    self.assertNotIn("audio_url", recent.json()["episodes"][0])
                    episode = client.get("/api/agent/episodes/ep-1", headers=agent)
                    self.assertEqual(episode.status_code, 200)
                    self.assertEqual(episode.json()["youtube_url"], "https://www.youtube.com/watch?v=abc123")
                    self.assertEqual(client.get("/api/agent/episodes/missing", headers=agent).status_code, 404)
                    self.assertEqual(client.get("/api/agent/catalog", headers=agent).status_code, 200)
                    self.assertEqual(client.get("/api/recent", headers=agent).status_code, 401)
                    self.assertEqual(
                        client.post("/api/partner/ask", headers=agent, json={"question": "hope"}).status_code,
                        401,
                    )
                    self.assertEqual(
                        client.get("/api/agent/recent", headers={"Authorization": "Bearer site-code"}).status_code,
                        401,
                    )

                    denied = client.post("/api/ask", headers=partner, json={"question": "hope"})
                    self.assertEqual(denied.status_code, 401)
                    first = client.post("/api/partner/ask", headers=partner, json={"question": "hope"})
                    self.assertEqual(first.status_code, 200)
                    second = client.post("/api/partner/ask", headers=partner, json={"question": "hope"})
                    self.assertEqual(second.status_code, 429)
                    self.assertEqual(client.get("/api/agent/recent", headers=partner).status_code, 401)
            finally:
                self._restore(previous)

    def test_a_share_token_opens_without_the_access_code(self):
        from app.db import record_search

        with TemporaryDirectory() as tmp:
            previous, client, app = self._client(Path(tmp))
            try:
                with client:
                    published = "2026-10-20T00:00:00+00:00"
                    app.state.conn.execute(
                        """
                        INSERT INTO episodes (
                          id, show, title, description, published_at, duration_sec, audio_url,
                          participants_json, youtube_id, status, updated_at
                        ) VALUES (?, 'sermon', 'Grace', '', ?, 1800, 'https://example.com/a.mp3', '[]', 'abc123', 'indexed', ?)
                        """,
                        ("ep-share", published, published),
                    )
                    app.state.conn.execute(
                        """
                        INSERT INTO segments (episode_id, speaker, start_sec, end_sec, text)
                        VALUES ('ep-share', 'Josh Howerton', 0, 20, 'Grace is a gift.')
                        """
                    )
                    app.state.conn.commit()
                    segment_id = app.state.conn.execute(
                        "SELECT id FROM segments WHERE episode_id = 'ep-share'"
                    ).fetchone()["id"]
                    search_id = record_search(
                        app.state.activity,
                        published,
                        "What is grace?",
                        "sermon",
                        "all",
                        1,
                        "model",
                        10,
                        20,
                        0.001,
                        None,
                        "Josh Howerton calls grace a gift.",
                        [{"segment_id": segment_id, "episode_id": "ep-share", "timestamp": "0:00"}],
                    )
                    self.assertEqual(client.get(f"/api/answers/{search_id}").status_code, 401)
                    self.assertEqual(client.post(f"/api/answers/{search_id}/share").status_code, 401)
                    self.assertEqual(client.post("/api/session", json={"code": "site-code"}).status_code, 200)
                    minted = client.post(f"/api/answers/{search_id}/share")
                    self.assertEqual(minted.status_code, 200)
                    path = minted.json()["share_path"]
                    token = path.removeprefix("/a/")
                    self.assertNotEqual(token, str(search_id))
                    again = client.post(f"/api/answers/{search_id}/share")
                    self.assertEqual(again.json()["share_path"], path)
                    client.cookies.clear()
                    hidden = client.get(f"/api/answers/{search_id}")
                    self.assertEqual(hidden.status_code, 401)
                    public = client.get(f"/api/answers/{token}")
                    self.assertEqual(public.status_code, 200)
                    body = public.json()
                    self.assertEqual(body["question"], "What is grace?")
                    self.assertEqual(body["answer"], "Josh Howerton calls grace a gift.")
                    self.assertEqual(body["citations"][0]["text"], "Grace is a gift.")
                    self.assertNotIn("search_id", body)
                    self.assertNotIn("id", body)
                    page = client.get(path)
                    self.assertEqual(page.status_code, 200)
                    self.assertIn("is-public-share", page.text)
                    legacy = client.get(f"/a/{search_id}")
                    self.assertEqual(legacy.status_code, 200)
                    self.assertIn("Access code", legacy.text)
                    self.assertEqual(client.get("/api/answers/not-a-real-token").status_code, 404)
                    self.assertEqual(client.get("/a/not-a-real-token").status_code, 404)
            finally:
                self._restore(previous)


class AdminSyncTests(unittest.TestCase):
    def test_manual_check_starts_in_the_background(self):
        import os
        import threading

        from fastapi.testclient import TestClient

        from app.api import app
        from app.db import meta_set

        keys = ("DATABASE_PATH", "ACTIVITY_PATH", "ADMIN_PW", "LP_SCHEDULER")
        previous = {key: os.environ.get(key) for key in keys}
        called = threading.Event()

        def fake_sync(settings=None, **kwargs):
            called.set()
            return {"created": 1, "processed": 1, "failed": 0, "queued": 1}

        try:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                os.environ["DATABASE_PATH"] = str(root / "lp.sqlite")
                os.environ["ACTIVITY_PATH"] = str(root / "activity.sqlite")
                os.environ["ADMIN_PW"] = "admin-sync-test"
                os.environ["LP_SCHEDULER"] = "0"
                with patch("app.api.run_sync", fake_sync), TestClient(app) as client:
                    denied = client.post("/api/admin/sync")
                    self.assertEqual(denied.status_code, 401)

                    opened = client.post("/api/admin/session", json={"password": "admin-sync-test"})
                    self.assertEqual(opened.status_code, 200)

                    meta_set(app.state.conn, "sync_running", "1")
                    busy = client.post("/api/admin/sync")
                    self.assertEqual(busy.json(), {"started": False, "reason": "A check is already running."})
                    self.assertFalse(called.is_set())

                    meta_set(app.state.conn, "sync_running", "0")
                    started = client.post("/api/admin/sync")
                    self.assertEqual(started.status_code, 200)
                    self.assertEqual(started.json(), {"started": True})
                    self.assertTrue(called.wait(3))

                    status = client.get("/api/admin/sync")
                    self.assertEqual(status.status_code, 200)
                    self.assertIn("syncing", status.json())
                    self.assertIn("last_sync_at", status.json())
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
