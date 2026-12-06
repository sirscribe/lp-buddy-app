"""Hybrid keyword and vector retrieval over transcript chunks."""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
from itertools import combinations
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import numpy as np

PAGE_SIZE = 8

_STOP = {
    "a", "an", "the", "of", "to", "and", "for", "in", "on", "your", "you",
    "is", "it", "that", "this", "with", "from", "at", "be", "are", "do",
    "they", "what", "about", "say", "says", "said", "how", "does", "did",
    "mention", "mentions", "mentioned", "talk", "talks", "talked", "talking",
    "discuss", "discusses", "discussed", "tell", "tells", "told",
    "have", "has", "had", "having", "looking", "was", "were", "their", "them",
    "his", "her", "its", "not", "just", "why", "but", "can", "will", "would",
    "could", "should", "there", "here", "when", "where", "who", "which",
    "been", "being", "into", "over", "than", "then", "also", "very", "really",
    "some", "any", "all", "our", "out", "got", "get",
}

# A title hit should still show up when the transcript missed the name.
_TITLE_EPISODES = 8
_TITLE_PER_EPISODE = 2
_TITLE_LEAD = 8

# Pastor Paul is Paul Cunningham, a Live Free host. Bare "paul" stays the
# apostle, because that name is all over the transcripts.
# Janna Howerton is Josh's wife. Transcripts spell her Janna, Jana, and Janet.
_HOST_MENTION = re.compile(
    r"\bpastor\s+paul(?:\s+cunningham)?\b|\bpaul\s+cunningham\b"
    r"|\bpastor\s+josh(?:\s+howerton)?\b|\bjosh\s+howerton\b|\bjosh\b"
    r"|\bpastor\s+carlos(?:\s+erazo)?\b|\bcarlos\s+erazo\b"
    r"|\bjanna(?:\s+howerton)?\b|\bjanet(?:\s+howerton)?\b|\bjana(?:\s+howerton)?\b",
    re.IGNORECASE,
)
_HOST_NAME = (
    ("janna", "Janna Howerton"),
    ("janet", "Janna Howerton"),
    ("jana", "Janna Howerton"),
    ("paul", "Paul Cunningham"),
    ("josh", "Josh Howerton"),
    ("carlos", "Carlos Erazo"),
)
_JANNA_FTS = '("Janna" OR "Jana" OR "Janet")'


def _fold_hosts(question: str) -> tuple[str, list[str]]:
    names: list[str] = []

    def replace(match: re.Match) -> str:
        text = match.group(0).casefold()
        canonical = next(name for key, name in _HOST_NAME if key in text)
        if canonical not in names:
            names.append(canonical)
        return " "

    return _HOST_MENTION.sub(replace, question), names


# Capitalized topic words stay in the text query. A leftover name does not,
# once the question already has a topic.
_COMMON = {
    "power", "holy", "spirit", "historical", "christianity", "america", "american",
    "marriage", "israel", "fellowship", "life", "groups", "grace", "forgiveness",
    "church", "god", "jesus", "christ", "bible", "scripture", "christian",
    "christians", "date", "night", "question", "questions", "bless", "blessed",
    "blessing", "blessings", "three", "ways", "way", "serve", "serving", "wife",
    "wives", "week", "weeks", "ask", "asking", "love", "faith", "prayer", "prayers",
    "sabbath", "worship", "sermon", "gospel", "heaven", "hell", "sin", "covenant",
    "single", "married", "husband", "husbands", "woman", "women", "man", "men",
    "good", "free", "building", "message", "weekend", "people", "thing", "things",
    "time", "year", "years", "day", "days", "today", "family", "heart", "help",
    "word", "words", "lord", "father", "book", "verse", "dating", "relationship",
    "pastor", "pastors", "first", "second", "best", "true", "real", "right",
    "great", "little", "long", "new", "old", "next", "many", "every", "both",
    "home", "work", "give", "gift", "gifts", "find", "leave", "stay", "never",
    "fight", "poor", "money", "world", "culture", "nation", "answer", "answers",
    "need", "want", "make", "know", "think", "more", "most", "only", "other",
    "another", "same", "part", "point", "kind", "children", "child", "kids",
}


def _tokens(text: str) -> list[str]:
    words = re.findall(r"[A-Za-z0-9']{3,}", text)
    kept = []
    seen: set[str] = set()
    for word in words:
        token = word.replace('"', "").strip("'")
        key = token.casefold()
        if len(key) < 3 or key in _STOP or key in seen:
            continue
        seen.add(key)
        kept.append(token)
    return kept


def _name_token(token: str) -> bool:
    """A capitalized word that is not an ordinary topic word."""
    if " " in token or token.casefold() in _COMMON or token.casefold() in _STOP:
        return False
    if len(token) < 3 or not token[:1].isupper() or token.isupper():
        return False
    rest = token[1:].replace("'", "")
    return rest.isalpha() and rest.islower()


def query_terms(question: str) -> tuple[list[str], list[str]]:
    """People to boost, and the words that have to appear in the passage.

    Josh Howerton and Carlos Erazo are speakers. A question that names them is
    about what they said, not about a sentence that contains their names.
    Janna Howerton is Josh's wife. With a short question she stays in the text
    query, under every transcript spelling. Once the question has a real topic,
    her name is only a boost, so it cannot hide the passage.
    Paul Cunningham stays in the text query so the apostle Paul does not match
    a question about the host. Any other name is dropped once three topic
    words remain, and is used only as a boost.
    """
    folded, hosts = _fold_hosts(question)
    words = _tokens(folded)
    names = [word for word in words if _name_token(word)]
    people = list(hosts)
    for name in names:
        if name not in people:
            people.append(name)
    topical = [word for word in words if word not in names]
    lexical: list[str] = []
    if "Paul Cunningham" in people:
        lexical.append("Paul Cunningham")
    if "Janna Howerton" in people and len(topical) < 3:
        lexical.append("Janna Howerton")
    if not topical and not lexical:
        for host in ("Josh Howerton", "Carlos Erazo"):
            if host in people:
                lexical.append(host)
    if names and len(topical) >= 3:
        lexical.extend(topical)
    else:
        lexical.extend(words)
    seen: set[str] = set()
    ordered = []
    for word in lexical:
        key = word.casefold()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(word)
    return people, ordered[:8]


def content_words(question: str) -> list[str]:
    """Topic words, in order, with question framing and speaker names removed."""
    return query_terms(question)[1]


def fts_query(question: str) -> str:
    """Topic words have to show up together.

    One or two topic words must all occur. With three or more, a passage can
    miss one word, so a common word cannot match on its own and an extra
    modifier cannot throw away the whole topic.
    """
    kept = content_words(question)
    if not kept:
        return ""
    if len(kept) <= 2:
        return " AND ".join(_quote_term(word) for word in kept)
    needed = len(kept) - 1
    clauses = []
    for combo in combinations(kept, needed):
        clauses.append("(" + " AND ".join(_quote_term(word) for word in combo) + ")")
    return " OR ".join(clauses)


def _quote_term(word: str) -> str:
    """Janna's name is searched under every spelling the transcripts use."""
    if word == "Janna Howerton":
        return _JANNA_FTS
    return f'"{word}"'


def _fts_ids(conn: sqlite3.Connection, sql: str, query: str, limit: int) -> list[str]:
    if not query:
        return []
    try:
        rows = conn.execute(sql, (query, limit)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [str(row[0]) for row in rows]


def keyword_segment_ids(conn: sqlite3.Connection, question: str, limit: int = 40) -> list[int]:
    query = fts_query(question)
    raw = _fts_ids(
        conn,
        "SELECT segment_id FROM segments_fts WHERE segments_fts MATCH ? ORDER BY rank LIMIT ?",
        query,
        limit,
    )
    return [int(value) for value in raw]


def keyword_episode_ids(
    conn: sqlite3.Connection,
    question: str,
    limit: int = 4,
    query: str | None = None,
) -> list[str]:
    return _fts_ids(
        conn,
        "SELECT episode_id FROM episodes_fts WHERE episodes_fts MATCH ? ORDER BY rank LIMIT ?",
        fts_query(question) if query is None else query,
        limit,
    )


def title_lead_ids(
    conn: sqlite3.Connection,
    question: str,
    scope: SearchScope,
    matched: list[int],
    query: str | None = None,
) -> list[int]:
    """Passages from episodes whose titles match the topic words.

    Transcript hits inside those episodes come first. When the title matches
    and the transcript never says the words, the opening passages stand in so
    the episode can still be found.
    """
    episode_ids = episodes_in_scope(
        conn,
        keyword_episode_ids(conn, question, limit=_TITLE_EPISODES, query=query),
        scope,
    )
    if not episode_ids:
        return []
    matched_set = set(matched)
    order = {segment_id: index for index, segment_id in enumerate(matched)}
    placeholders = ",".join("?" for _ in episode_ids)
    rows = conn.execute(
        f"""
        SELECT id, episode_id FROM segments
        WHERE episode_id IN ({placeholders})
        ORDER BY start_sec, id
        """,
        episode_ids,
    ).fetchall()
    by_episode: dict[str, list[sqlite3.Row]] = {episode_id: [] for episode_id in episode_ids}
    for row in rows:
        by_episode[row["episode_id"]].append(row)
    lead: list[int] = []
    for episode_id in episode_ids:
        rows_for = by_episode.get(episode_id, [])
        hits = [int(row["id"]) for row in rows_for if int(row["id"]) in matched_set]
        hits.sort(key=lambda segment_id: order[segment_id])
        # One opening passage is enough to find an episode the transcript missed.
        chosen = hits[:_TITLE_PER_EPISODE] or [int(row["id"]) for row in rows_for[:1]]
        for segment_id in chosen:
            if segment_id not in lead:
                lead.append(segment_id)
            if len(lead) >= _TITLE_LEAD:
                return lead
    return lead


@dataclass(frozen=True)
class SearchScope:
    """A narrowing of the one catalog. Empty fields leave that axis open."""

    show: str | None = None
    start: str | None = None
    end: str | None = None

    def is_open(self) -> bool:
        return self.show is None and self.start is None and self.end is None


_RELATIVE_TIME = re.compile(r"^(\d{1,3})([wm])$")


def _aware(now: datetime | None) -> datetime:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _months_ago(moment: datetime, months: int) -> datetime:
    index = moment.year * 12 + (moment.month - 1) - months
    year, month_index = divmod(index, 12)
    month = month_index + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def resolve_scope(show: str, time: str, now: datetime | None = None) -> SearchScope:
    """Turn the page's show and time choices into a catalog window."""
    if show == "all":
        show_value = None
    elif show in {"sermon", "live_free"}:
        show_value = show
    else:
        raise ValueError(show)
    if time == "all":
        return SearchScope(show_value)
    if time == "week":
        moment = _aware(now)
        return SearchScope(show_value, (moment - timedelta(days=7)).isoformat())
    relative = _RELATIVE_TIME.fullmatch(time)
    if relative:
        count = int(relative.group(1))
        if count < 1 or count > 120:
            raise ValueError(time)
        moment = _aware(now)
        if relative.group(2) == "w":
            start = moment - timedelta(weeks=count)
        else:
            start = _months_ago(moment, count)
        return SearchScope(show_value, start.isoformat())
    if len(time) == 4 and time.isdigit():
        year = int(time)
        if 2000 <= year <= 2100:
            return SearchScope(show_value, f"{year:04d}-01-01", f"{year + 1:04d}-01-01")
    raise ValueError(time)


def catalog_years(conn: sqlite3.Connection) -> list[int]:
    rows = conn.execute(
        """
        SELECT DISTINCT substr(published_at, 1, 4) AS year
        FROM episodes
        WHERE status = 'indexed' AND length(published_at) >= 4
        ORDER BY year
        """
    ).fetchall()
    years = []
    for row in rows:
        try:
            years.append(int(row["year"]))
        except (TypeError, ValueError):
            continue
    return years


def _episode_predicates(scope: SearchScope, alias: str = "e") -> tuple[str, list]:
    clauses = [f"{alias}.status = 'indexed'"]
    params: list = []
    if scope.show:
        clauses.append(f"{alias}.show = ?")
        params.append(scope.show)
    if scope.start:
        clauses.append(f"{alias}.published_at >= ?")
        params.append(scope.start)
    if scope.end:
        clauses.append(f"{alias}.published_at < ?")
        params.append(scope.end)
    return " AND ".join(clauses), params


def _matching_ids(
    conn: sqlite3.Connection,
    query: str,
    scope: SearchScope,
    limit: int | None = None,
) -> list[int]:
    if not query:
        return []
    where, params = _episode_predicates(scope)
    sql = f"""
        SELECT segment_id FROM segments_fts
        WHERE segments_fts MATCH ?
          AND episode_id IN (SELECT id FROM episodes e WHERE {where})
        ORDER BY rank
    """
    args: list = [query, *params]
    if limit is not None:
        sql += " LIMIT ?"
        args.append(limit)
    try:
        rows = conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        return []
    return [int(row[0]) for row in rows]


def matching_segment_ids(conn: sqlite3.Connection, question: str, scope: SearchScope | None = None) -> list[int]:
    """Every chunk whose text matches, in FTS rank order. One row is one place."""
    scope = scope or SearchScope()
    return _matching_ids(conn, fts_query(question), scope)


def episodes_in_scope(conn: sqlite3.Connection, episode_ids: list[str], scope: SearchScope) -> list[str]:
    if not episode_ids or scope.is_open():
        return episode_ids
    where, params = _episode_predicates(scope)
    placeholders = ",".join("?" for _ in episode_ids)
    rows = conn.execute(
        f"SELECT id FROM episodes e WHERE e.id IN ({placeholders}) AND {where}",
        (*episode_ids, *params),
    ).fetchall()
    allowed = {row["id"] for row in rows}
    return [episode_id for episode_id in episode_ids if episode_id in allowed]


def segments_in_scope(conn: sqlite3.Connection, segment_ids: list[int], scope: SearchScope) -> list[int]:
    if not segment_ids or scope.is_open():
        return segment_ids
    where, params = _episode_predicates(scope)
    placeholders = ",".join("?" for _ in segment_ids)
    rows = conn.execute(
        f"""
        SELECT s.id FROM segments s
        JOIN episodes e ON e.id = s.episode_id
        WHERE s.id IN ({placeholders}) AND {where}
        """,
        (*segment_ids, *params),
    ).fetchall()
    allowed = {int(row["id"]) for row in rows}
    return [segment_id for segment_id in segment_ids if segment_id in allowed]


class VectorIndex:
    def __init__(self):
        self._signature = None
        self._matrix = None
        self._ids: list[int] = []

    def _load(self, conn: sqlite3.Connection) -> None:
        count = conn.execute("SELECT COUNT(*) AS n FROM segments WHERE embedding IS NOT NULL").fetchone()["n"]
        signature = (count, conn.execute("SELECT MAX(id) AS n FROM segments").fetchone()["n"])
        if signature == self._signature and self._matrix is not None:
            return
        rows = conn.execute(
            "SELECT id, embedding FROM segments WHERE embedding IS NOT NULL ORDER BY id"
        ).fetchall()
        if not rows:
            self._matrix = None
            self._ids = []
            self._signature = signature
            return
        vectors = [np.frombuffer(row["embedding"], dtype=np.float32) for row in rows]
        matrix = np.vstack(vectors)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1
        self._matrix = matrix / norms
        self._ids = [int(row["id"]) for row in rows]
        self._signature = signature

    def search_scored(
        self,
        conn: sqlite3.Connection,
        query: list[float],
        limit: int = 40,
    ) -> list[tuple[int, float]]:
        self._load(conn)
        if self._matrix is None:
            return []
        vector = np.asarray(query, dtype=np.float32)
        norm = np.linalg.norm(vector) or 1
        scores = self._matrix @ (vector / norm)
        order = np.argsort(-scores)[:limit]
        return [(self._ids[int(index)], float(scores[int(index)])) for index in order]

    def search(self, conn: sqlite3.Connection, query: list[float], limit: int = 40) -> list[int]:
        return [segment_id for segment_id, _score in self.search_scored(conn, query, limit)]

    def best_in_episode(self, conn: sqlite3.Connection, query: list[float], episode_id: str, limit: int = 2) -> list[int]:
        self._load(conn)
        if self._matrix is None:
            return []
        allowed = {
            int(row["id"])
            for row in conn.execute("SELECT id FROM segments WHERE episode_id = ?", (episode_id,))
        }
        if not allowed:
            return []
        vector = np.asarray(query, dtype=np.float32)
        norm = np.linalg.norm(vector) or 1
        scores = self._matrix @ (vector / norm)
        ranked = np.argsort(-scores)
        chosen = []
        for index in ranked:
            segment_id = self._ids[int(index)]
            if segment_id in allowed:
                chosen.append(segment_id)
            if len(chosen) >= limit:
                break
        return chosen


def reciprocal_rank(
    lists: list[list[int]],
    k: int = 60,
    weights: list[float] | None = None,
) -> list[int]:
    scores: dict[int, float] = {}
    if weights is None:
        weights = [1.0] * len(lists)
    for weight, ranked in zip(weights, lists):
        if weight <= 0:
            continue
        for position, segment_id in enumerate(ranked):
            scores[segment_id] = scores.get(segment_id, 0.0) + weight / (k + position + 1)
    return sorted(scores, key=scores.get, reverse=True)


def diverse(conn: sqlite3.Connection, ranked_ids: list[int], limit: int = 8, per_episode: int = 3) -> list[int]:
    if not ranked_ids:
        return []
    placeholders = ",".join("?" for _ in ranked_ids)
    rows = conn.execute(
        f"SELECT id, episode_id FROM segments WHERE id IN ({placeholders})",
        ranked_ids,
    ).fetchall()
    episodes = {int(row["id"]): row["episode_id"] for row in rows}
    chosen: list[int] = []
    counts: dict[str, int] = {}
    for segment_id in ranked_ids:
        episode_id = episodes.get(segment_id)
        if episode_id is None:
            continue
        if counts.get(episode_id, 0) >= per_episode:
            continue
        chosen.append(segment_id)
        counts[episode_id] = counts.get(episode_id, 0) + 1
        if len(chosen) >= limit:
            break
    if len(chosen) < min(limit, len(ranked_ids)):
        for segment_id in ranked_ids:
            if segment_id not in chosen:
                chosen.append(segment_id)
            if len(chosen) >= limit:
                break
    return chosen


def _and_query(terms: list[str]) -> str:
    return " AND ".join(f'"{term}"' for term in terms)


def _window_queries(terms: list[str]) -> list[str]:
    """Consecutive topic phrases. A paraphrase can still share one of them."""
    if len(terms) < 3:
        return []
    return [_and_query(terms[index:index + 3]) for index in range(len(terms) - 2)]


def _stem(word: str) -> str:
    word = word.casefold().replace("'", "")
    for _ in range(2):
        for suffix in ("ingly", "ing", "ed", "es", "s"):
            if len(word) > len(suffix) + 2 and word.endswith(suffix):
                word = word[: -len(suffix)]
                break
        else:
            break
    return word


def _term_stems(terms: list[str]) -> set[str]:
    stems = set()
    for term in terms:
        for part in term.split():
            stems.add(_stem(part))
    return stems


# These words show up in a huge share of sermons, so raw BM25 repetition
# ("blessed, blessed, blessed") outranks a real answer. They still match.
# The stemmer turns "blessed" and "jesus" into these same stems.
_FREQUENT_STEMS = {_stem(word) for word in ("bless", "god", "jesus", "christ", "lord")}


def _frequent_stem(term: str) -> bool:
    return _stem(term) in _FREQUENT_STEMS


def _distinctive_terms(terms: list[str]) -> list[str]:
    return [term for term in terms if not _frequent_stem(term)]


def _coverage_terms(terms: list[str]) -> list[str]:
    """Rare words decide coverage. A common word cannot carry a passage by itself."""
    distinctive = _distinctive_terms(terms)
    return distinctive or terms


def overlap_count(terms: list[str], text: str) -> int:
    """How many topic words show up, so 'blessed' counts as 'blessing'."""
    if not terms or not text:
        return 0
    text_stems = {_stem(token) for token in re.findall(r"[A-Za-z0-9']{3,}", text)}
    return len(_term_stems(terms) & text_stems)


def _segment_texts(conn: sqlite3.Connection, segment_ids: list[int]) -> dict[int, str]:
    if not segment_ids:
        return {}
    placeholders = ",".join("?" for _ in segment_ids)
    rows = conn.execute(
        f"SELECT id, text FROM segments WHERE id IN ({placeholders})",
        segment_ids,
    ).fetchall()
    return {int(row["id"]): row["text"] for row in rows}


def prefer_coverage(conn: sqlite3.Connection, terms: list[str], ranked_ids: list[int], limit: int = 80) -> list[int]:
    """Passages that use more of the question outrank a generic 'blessed' line."""
    if len(terms) < 2 or len(ranked_ids) < 2:
        return ranked_ids
    head = ranked_ids[:limit]
    texts = _segment_texts(conn, head)
    overlaps = {segment_id: overlap_count(terms, texts.get(segment_id, "")) for segment_id in head}
    if len(set(overlaps.values())) <= 1:
        return ranked_ids
    ordered = sorted(head, key=lambda segment_id: -overlaps[segment_id])
    return ordered + ranked_ids[len(head):]


def boosted_ids(conn: sqlite3.Connection, people: list[str], candidate_ids: list[int]) -> list[int]:
    """Candidates spoken by, or featuring, a person the question named.

    This reorders matches. It does not drop a passage that never says the name.
    """
    if not people or not candidate_ids:
        return []
    wanted = {person.casefold() for person in people}
    placeholders = ",".join("?" for _ in candidate_ids)
    rows = conn.execute(
        f"""
        SELECT s.id, s.speaker, e.preacher, e.participants_json
        FROM segments s
        JOIN episodes e ON e.id = s.episode_id
        WHERE s.id IN ({placeholders})
        """,
        candidate_ids,
    ).fetchall()
    matched: set[int] = set()
    for row in rows:
        names = [row["speaker"] or "", row["preacher"] or ""]
        try:
            names.extend(json.loads(row["participants_json"] or "[]"))
        except json.JSONDecodeError:
            pass
        if any(str(name).casefold() in wanted for name in names if name):
            matched.add(int(row["id"]))
    return [segment_id for segment_id in candidate_ids if segment_id in matched]


def _dedupe(segment_ids: list[int]) -> list[int]:
    ordered = []
    seen: set[int] = set()
    for segment_id in segment_ids:
        if segment_id in seen:
            continue
        seen.add(segment_id)
        ordered.append(segment_id)
    return ordered


def _has_embeddings(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM segments WHERE embedding IS NOT NULL LIMIT 1"
    ).fetchone() is not None


def _semantic_ids(
    conn: sqlite3.Connection,
    question: str,
    terms: list[str],
    embedder,
    index: VectorIndex,
    scope: SearchScope,
) -> list[int]:
    """Vector neighbors that still share two topic words with the question."""
    if not _has_embeddings(conn):
        return []
    scored = index.search_scored(conn, embedder.embed_query(question), limit=80)
    if not scored:
        return []
    allowed = set(segments_in_scope(conn, [segment_id for segment_id, _score in scored], scope))
    scored = [(segment_id, score) for segment_id, score in scored if segment_id in allowed]
    texts = _segment_texts(conn, [segment_id for segment_id, _score in scored])
    chosen = []
    for segment_id, _score in scored:
        if overlap_count(terms, texts.get(segment_id, "")) >= 2:
            chosen.append(segment_id)
        if len(chosen) >= 40:
            break
    return chosen


def _rank_within(
    conn: sqlite3.Connection,
    question: str,
    embedder,
    index: VectorIndex,
    scope: SearchScope,
    matched: list[int],
    people: list[str],
    terms: list[str],
    query: str,
) -> list[int]:
    """Order one candidate set. Vector hits have to be in that set."""
    lead = title_lead_ids(conn, question, scope, matched, query=query)
    if not matched:
        return lead
    query_vector = embedder.embed_query(question)
    coverage = _coverage_terms(terms)
    keyword_ids = prefer_coverage(conn, coverage, matched[:120])[:40]
    keyword_set = set(matched)
    vector_ids = [
        segment_id
        for segment_id in index.search(conn, query_vector, limit=40)
        if segment_id in keyword_set
    ]
    extra: list[int] = []
    for episode_id in episodes_in_scope(conn, keyword_episode_ids(conn, question, limit=3, query=query), scope):
        extra.extend(
            segment_id
            for segment_id in index.best_in_episode(conn, query_vector, episode_id, limit=2)
            if segment_id in keyword_set
        )
    # A named phrase such as "predestination" should not be diluted by
    # nearby but unrelated passages from other episodes.
    # A short question that still has a rare word leans on the embedding list.
    # A question made only of words like "bless" does not: chunk embeddings
    # put closing prayers in that same neighborhood, and the later rerank
    # scores the sentence instead.
    lists = [keyword_ids, vector_ids, extra]
    weights = [1.0, 1.0, 1.0]
    if len(terms) <= 5 and _distinctive_terms(terms) and vector_ids:
        weights[1] = 2.0
    boost = boosted_ids(conn, people, keyword_ids)
    if boost:
        lists.append(boost)
        weights.append(1.0)
    ranked = prefer_coverage(conn, coverage, reciprocal_rank(lists, weights=weights))
    first = diverse(conn, ranked, limit=PAGE_SIZE)
    return _dedupe(lead + first + ranked + matched)


def _fallback_ids(
    conn: sqlite3.Connection,
    question: str,
    embedder,
    index: VectorIndex,
    scope: SearchScope,
    people: list[str],
    terms: list[str],
    tight_ids: list[int],
    loose_ids: list[int],
) -> list[int]:
    """Retry a thin result with shorter phrases and nearby embeddings.

    The exact wording can miss a paraphrase. Each run of three topic words is
    its own search, then fused with the vector neighbors that still share the topic.
    """
    lists: list[list[int]] = []
    if tight_ids:
        # A passage that contains every topic word stays ahead of a partial one.
        lists.extend([tight_ids, tight_ids])
    elif loose_ids:
        lists.append(loose_ids)
    for window in _window_queries(terms):
        found = _matching_ids(conn, window, scope, limit=20)
        if found:
            lists.append(found)
    semantic = _semantic_ids(conn, question, terms, embedder, index, scope)
    if semantic:
        lists.append(semantic)
    pool = _dedupe([segment_id for group in lists for segment_id in group])
    boost = boosted_ids(conn, people, pool)
    if boost:
        lists.append(boost)
    lead = title_lead_ids(conn, question, scope, loose_ids)
    if not lists:
        return lead
    ranked = prefer_coverage(conn, _coverage_terms(terms), reciprocal_rank(lists))
    first = diverse(conn, ranked, limit=PAGE_SIZE)
    return _dedupe(lead + first + ranked)


def _order_collected(conn: sqlite3.Connection, question: str, embedder, index: VectorIndex, scope: SearchScope) -> list[int]:
    """Best passages first, before the short-question rerank. One id is one place."""
    people, terms = query_terms(question)
    loose = fts_query(question)
    if not loose:
        query_vector = embedder.embed_query(question)
        vector_ids = segments_in_scope(conn, index.search(conn, query_vector, limit=40), scope)
        extra: list[int] = []
        for episode_id in episodes_in_scope(conn, keyword_episode_ids(conn, question, limit=3), scope):
            extra.extend(index.best_in_episode(conn, query_vector, episode_id, limit=2))
        extra = segments_in_scope(conn, extra, scope)
        ranked = reciprocal_rank([vector_ids, extra])
        first = diverse(conn, ranked, limit=PAGE_SIZE)
        return _dedupe(first + ranked)
    tight = _and_query(terms) if len(terms) >= 3 else ""
    tight_ids = _matching_ids(conn, tight, scope) if tight else []
    loose_ids = _matching_ids(conn, loose, scope) if not tight_ids else []
    # Passages that contain every topic word are the result. A generic
    # "blessed" line is missing the rest of the question, so it stays out.
    # When nothing has the whole topic, shorter phrases and embeddings retry it.
    if tight_ids:
        return _rank_within(conn, question, embedder, index, scope, tight_ids, people, terms, tight)
    if len(terms) >= 3:
        return _fallback_ids(
            conn, question, embedder, index, scope, people, terms, tight_ids, loose_ids
        )
    if loose_ids:
        return _rank_within(conn, question, embedder, index, scope, loose_ids, people, terms, loose)
    return title_lead_ids(conn, question, scope, loose_ids)


_BLESS_WORD = re.compile(r"\bbless\w*\b", re.IGNORECASE)
_PERSON_WORD = re.compile(
    r"\b(?:you|ya|her|him|them|your|wife|wives|husband|husbands|spouse|spouses)\b",
    re.IGNORECASE,
)
_ABOUT_LITURGY = re.compile(
    r"\b(?:beatitudes?|benediction|sermon on the mount|blessed are|closing prayer|salvation prayer)\b",
    re.IGNORECASE,
)
_LITURGICAL_BLESS = re.compile(
    r"\bblessed\s+are\b|\bblessed\s+be\b|\bmay\s+(?:god|the\s+lord|he)\s+bless\b"
    r"|\b(?:god|the\s+lord)\s+bless\s+you\b|\bbenediction\b"
    r"|\bwe\s+love\s+you\s+and\s+bless\s+you\b",
    re.IGNORECASE,
)
_AMEN = re.compile(r"\bamen\b", re.IGNORECASE)
_PRAYER_WORD = re.compile(r"\bpray(?:er|ing|ed)?\b", re.IGNORECASE)
_JESUS_NAME = re.compile(r"\bin\s+(?:jesus|christ)(?:'s)?\s+name\b", re.IGNORECASE)
_ADDRESS_BLESS = re.compile(
    r"\b(?:bless|blessing)\s+(?:you|ya|her|him|them|your|his|their)\b",
    re.IGNORECASE,
)
_RERANK_HEAD = 50
_RERANK_POOL = 80
# A passage that asks how to bless someone outranks one that only repeats the word.
_QUESTION_BONUS = 2.0


def _wants_person_bless(question: str) -> bool:
    return _BLESS_WORD.search(question) is not None and _PERSON_WORD.search(question) is not None


def _about_liturgy(question: str) -> bool:
    return _ABOUT_LITURGY.search(question) is not None


def _blessing_question(text: str) -> str:
    """The question in the passage that is about blessing a person, if it has one."""
    for question in re.findall(r"[^.?!]{0,220}\?", text):
        if _BLESS_WORD.search(question) and _PERSON_WORD.search(question):
            return re.sub(r"\s+", " ", question).strip()
    return ""


def _liturgical_blessing(text: str) -> bool:
    """Beatitudes, benedictions, and closing prayers.

    A passage that itself asks how to bless someone is kept.
    """
    if _blessing_question(text):
        return False
    if _LITURGICAL_BLESS.search(text):
        return True
    amens = len(_AMEN.findall(text))
    if amens >= 2 and (_PRAYER_WORD.search(text) or _JESUS_NAME.search(text)):
        return True
    if amens >= 1 and _PRAYER_WORD.search(text) and _JESUS_NAME.search(text):
        return True
    if (
        _PRAYER_WORD.search(text)
        and re.search(r"\bblessed\b", text, re.IGNORECASE)
        and not _ADDRESS_BLESS.search(text)
    ):
        return True
    return False


def _fold_person(text: str) -> str:
    """Wife, husband, spouse, and you are the same role in a 'bless someone' question."""
    return _PERSON_WORD.sub("someone", text)


def _rerank_query(terms: list[str]) -> bool:
    """A short question whose lexical signal is mostly the word bless."""
    bless = _stem("bless")
    return bool(terms) and len(terms) <= 5 and any(_stem(term) == bless for term in terms)


def _cosine(left: list[float], right: list[float]) -> float:
    left_vector = np.asarray(left, dtype=np.float32)
    right_vector = np.asarray(right, dtype=np.float32)
    if left_vector.shape != right_vector.shape or left_vector.size == 0:
        return 0.0
    denom = float(np.linalg.norm(left_vector) * np.linalg.norm(right_vector))
    if denom == 0.0:
        return 0.0
    return float(np.dot(left_vector, right_vector) / denom)


def _meaning_line(question: str, text: str) -> str:
    fold = _wants_person_bless(question)
    line = _blessing_question(text) if fold else ""
    if not line:
        parts = [part.strip() for part in re.split(r"(?<=[.?!])\s+", text) if len(part.strip()) > 12]
        line = parts[0] if parts else text[:400]
    line = line[:400]
    return _fold_person(line) if fold else line


def _sentence_scores(question: str, lines: list[str], embedder) -> list[float]:
    if not lines:
        return []
    try:
        query_text = _fold_person(question) if _wants_person_bless(question) else question
        query = embedder.embed_query(query_text)
        vectors = embedder.embed_passages(lines)
    except Exception:
        return [0.0] * len(lines)
    if len(vectors) != len(lines):
        return [0.0] * len(lines)
    return [_cosine(query, vector) for vector in vectors]


def _merge_expansions(
    conn: sqlite3.Connection,
    scope: SearchScope,
    ordered: list[int],
    expansions: list[str],
) -> list[int]:
    """Fuller rewrites can add a paraphrase, without taking the first page from an exact hit."""
    if not expansions:
        return ordered
    extra: list[int] = []
    seen = set(ordered)
    for expansion in expansions:
        for segment_id in _matching_ids(conn, fts_query(expansion), scope, limit=15):
            if segment_id not in seen:
                seen.add(segment_id)
                extra.append(segment_id)
    if not extra:
        return ordered
    return _dedupe(ordered[:PAGE_SIZE] + extra + ordered[PAGE_SIZE:])


def _rerank_head(
    conn: sqlite3.Connection,
    question: str,
    terms: list[str],
    embedder,
    scope: SearchScope,
    ordered: list[int],
    expansions: list[str],
) -> list[int]:
    """Rerank the top candidates for a short bless question.

    The score is how close the passage's own question is to the search.
    Repeating 'blessed' does not help. Beatitudes and closing prayers drop out
    unless the search is about them.
    """
    if not _rerank_query(terms):
        return _merge_expansions(conn, scope, ordered, expansions)
    head_ids = ordered[:_RERANK_POOL]
    texts = _segment_texts(conn, head_ids)
    filtering = _BLESS_WORD.search(question) is not None and not _about_liturgy(question)
    pool: list[int] = []
    for segment_id in head_ids:
        text = texts.get(segment_id, "")
        if filtering and _liturgical_blessing(text):
            continue
        pool.append(segment_id)
        if len(pool) >= _RERANK_HEAD:
            break
    # "bless my wife" requires both words, so the date-night "blessing you"
    # passage never enters. The common word alone is wide enough to include it,
    # and the rerank then decides.
    distinctive = _distinctive_terms(terms)
    if _wants_person_bless(question) and 0 < len(distinctive) <= 1:
        frequent = [term for term in terms if _frequent_stem(term)]
        extra_query = " OR ".join(f'"{term}"' for term in frequent[:2])
        for segment_id in _matching_ids(conn, extra_query, scope, limit=40):
            if segment_id not in pool:
                pool.append(segment_id)
    for expansion in expansions:
        for segment_id in _matching_ids(conn, fts_query(expansion), scope, limit=15):
            if segment_id not in pool:
                pool.append(segment_id)
        if len(pool) >= _RERANK_POOL:
            break
    pool = pool[:_RERANK_POOL]
    if len(pool) < 2:
        return ordered
    texts = _segment_texts(conn, pool)
    keep = [
        segment_id
        for segment_id in pool
        if not (filtering and _liturgical_blessing(texts.get(segment_id, "")))
    ]
    if len(keep) < 2:
        return ordered
    lines = [_meaning_line(question, texts.get(segment_id, "")) for segment_id in keep]
    cosines = _sentence_scores(question, lines, embedder)
    wants = _wants_person_bless(question)
    scored: list[tuple[float, int]] = []
    for segment_id, cosine in zip(keep, cosines):
        value = cosine
        if wants and _blessing_question(texts.get(segment_id, "")):
            value += _QUESTION_BONUS
        scored.append((value, segment_id))
    scored.sort(key=lambda item: (-item[0], item[1]))
    ranked = [segment_id for _value, segment_id in scored]
    dropped = {segment_id for segment_id in pool if segment_id not in keep}
    rest = [segment_id for segment_id in ordered if segment_id not in ranked and segment_id not in dropped]
    if filtering and rest:
        rest_texts = _segment_texts(conn, rest)
        rest = [
            segment_id
            for segment_id in rest
            if not _liturgical_blessing(rest_texts.get(segment_id, ""))
        ]
    first = diverse(conn, ranked, limit=PAGE_SIZE)
    return _dedupe(first + ranked + rest)


def order_passages(
    conn: sqlite3.Connection,
    question: str,
    embedder,
    index: VectorIndex,
    scope: SearchScope,
    expansions: list[str] | None = None,
) -> list[int]:
    """Best passages first. One id is one place."""
    ordered = _order_collected(conn, question, embedder, index, scope)
    _people, terms = query_terms(question)
    return _rerank_head(conn, question, terms, embedder, scope, ordered, expansions or [])
