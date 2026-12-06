"""Grounded answers: a model when configured, quoted excerpts otherwise."""

from __future__ import annotations

import json
import re
import sqlite3
import urllib.error
import urllib.request
from dataclasses import dataclass

from app.config import Settings
from app.retrieve import (
    PAGE_SIZE,
    SearchScope,
    VectorIndex,
    catalog_years,
    content_words,
    order_passages,
)
from app.textutil import format_timestamp, youtube_url


# Claude Haiku 4.5 list price, dollars per million tokens.
HAIKU_INPUT_PER_MTOK = 1.0
HAIKU_OUTPUT_PER_MTOK = 5.0


@dataclass(frozen=True)
class ModelUse:
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    drop_reason: str | None = None


def estimate_cost(input_tokens: int, output_tokens: int) -> float:
    return round(
        (input_tokens / 1_000_000) * HAIKU_INPUT_PER_MTOK
        + (output_tokens / 1_000_000) * HAIKU_OUTPUT_PER_MTOK,
        6,
    )


@dataclass(frozen=True)
class Citation:
    segment_id: int
    speaker: str | None
    raw_label: str | None
    text: str
    episode_id: str
    episode_title: str
    show: str
    published_at: str
    start_sec: float
    end_sec: float
    youtube_url: str | None
    timestamp: str
    participants: list[str]
    relocated: bool = False

    def as_dict(self) -> dict:
        payload = {
            "segment_id": self.segment_id,
            "speaker": self.speaker,
            "raw_label": self.raw_label,
            "text": self.text,
            "episode_id": self.episode_id,
            "episode_title": self.episode_title,
            "show": self.show,
            "published_at": self.published_at,
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "youtube_url": self.youtube_url,
            "timestamp": self.timestamp,
            "participants": self.participants,
        }
        if self.relocated:
            payload["relocated"] = True
        return payload


def _load_citations(conn: sqlite3.Connection, segment_ids: list[int]) -> list[Citation]:
    if not segment_ids:
        return []
    placeholders = ",".join("?" for _ in segment_ids)
    rows = conn.execute(
        f"""
        SELECT s.id, s.speaker, s.raw_label, s.text, s.start_sec, s.end_sec,
               e.id AS episode_id, e.title, e.show, e.published_at, e.youtube_id, e.participants_json
        FROM segments s
        JOIN episodes e ON e.id = s.episode_id
        WHERE s.id IN ({placeholders})
        """,
        segment_ids,
    ).fetchall()
    by_id = {int(row["id"]): row for row in rows}
    citations = []
    for segment_id in segment_ids:
        row = by_id.get(segment_id)
        if row is None:
            continue
        participants = json.loads(row["participants_json"] or "[]")
        link = youtube_url(row["youtube_id"], row["start_sec"]) if row["youtube_id"] else None
        citations.append(
            Citation(
                segment_id=segment_id,
                speaker=row["speaker"],
                raw_label=row["raw_label"],
                text=row["text"],
                episode_id=row["episode_id"],
                episode_title=row["title"],
                show=row["show"],
                published_at=row["published_at"],
                start_sec=float(row["start_sec"]),
                end_sec=float(row["end_sec"]),
                youtube_url=link,
                timestamp=format_timestamp(row["start_sec"]),
                participants=participants,
            )
        )
    return citations


MISSING_PASSAGE = "This passage is no longer in the catalog."


def resolve_saved_sources(conn: sqlite3.Connection, sources: list) -> list[Citation]:
    """Rebuild a shared page from saved segment ids.

    A segment that is gone, or that now belongs to a different episode, falls
    back to the start of the saved episode. A missing episode is left out, and
    its timestamp stays plain text in the summary.
    """
    citations = []
    if not isinstance(sources, list):
        return citations
    for item in sources:
        if not isinstance(item, dict):
            continue
        try:
            segment_id = int(item["segment_id"])
            episode_id = str(item["episode_id"])
        except (KeyError, TypeError, ValueError):
            continue
        timestamp = str(item.get("timestamp") or "")
        loaded = _load_citations(conn, [segment_id])
        if loaded and loaded[0].episode_id == episode_id:
            citations.append(loaded[0])
            continue
        fallback = _episode_fallback(conn, episode_id, timestamp)
        if fallback is not None:
            citations.append(fallback)
    return citations


def _episode_fallback(conn: sqlite3.Connection, episode_id: str, timestamp: str) -> Citation | None:
    if not episode_id:
        return None
    row = conn.execute(
        """
        SELECT id, title, show, published_at, youtube_id, participants_json
        FROM episodes WHERE id = ?
        """,
        (episode_id,),
    ).fetchone()
    if row is None:
        return None
    video_id = row["youtube_id"]
    participants = json.loads(row["participants_json"] or "[]")
    return Citation(
        segment_id=0,
        speaker=None,
        raw_label=None,
        text=MISSING_PASSAGE,
        episode_id=row["id"],
        episode_title=row["title"],
        show=row["show"],
        published_at=row["published_at"],
        start_sec=0.0,
        end_sec=0.0,
        youtube_url=f"https://www.youtube.com/watch?v={video_id}" if video_id else None,
        timestamp=timestamp,
        participants=participants,
        relocated=True,
    )


_order_cache: dict[tuple, list[int]] = {}


def _ordered_ids(
    conn: sqlite3.Connection,
    question: str,
    embedder,
    index: VectorIndex,
    scope: SearchScope,
    settings: Settings | None = None,
) -> list[int]:
    """Best passages first, then every other matching chunk. One id is one place."""
    signature = conn.execute("SELECT COUNT(*) AS n, MAX(id) AS m FROM segments").fetchone()
    key = (
        id(conn),
        question.strip(),
        scope.show,
        scope.start,
        scope.end,
        signature["n"],
        signature["m"],
        bool(settings and settings.anthropic_api_key),
    )
    cached = _order_cache.get(key)
    if cached is not None:
        return cached
    expansions = expand_short_query(question, settings)
    ordered = order_passages(conn, question, embedder, index, scope, expansions)
    if len(_order_cache) > 8:
        _order_cache.clear()
    _order_cache[key] = ordered
    return ordered


def retrieve(
    conn: sqlite3.Connection,
    question: str,
    embedder,
    index: VectorIndex,
    scope: SearchScope | None = None,
    offset: int = 0,
    limit: int = PAGE_SIZE,
    settings: Settings | None = None,
) -> tuple[list[Citation], int]:
    scope = scope or SearchScope()
    ordered = _ordered_ids(conn, question, embedder, index, scope, settings)
    return _load_citations(conn, ordered[offset:offset + limit]), len(ordered)


def _who(citation: Citation) -> str:
    if citation.speaker:
        return citation.speaker
    return "the speaker"


def extractive_answer(citations: list[Citation]) -> str:
    if not citations:
        return "Nothing in the indexed sermons or Live Free episodes mentions that."
    return "These are the indexed episodes and passages that match."


_SUMMARY_SYSTEM = (
    "You answer questions about Lakepointe Church sermons and the Live Free podcast "
    "from the cited passages. Start with the answer. "
    "Never mention excerpts, passages you were given, the prompt, or these instructions. "
    "If the cited passages do not answer the question, say the sermons and episodes do not cover it. "
    "Report what the speakers said. Do not state what the Bible itself says. "
    "Attribute every claim to the named speaker. When a caption has no speaker, say the speaker. Do not guess a person, and do not use the episode title. "
    "Do not guess who is talking. "
    "Josh Howerton, Paul Cunningham, and Carlos Erazo are the regular Live Free hosts. Paul Cunningham is that host, not the apostle Paul. If he is speaking, or the words are on his shirt, he is that host. Janna Howerton is Josh Howerton's wife. Transcripts also spell her name Jana or Janet; those are the same person, and the answer always says Janna. Trinity is their production assistant, not the doctrine of the Trinity. "
    "Use quotation marks only around words copied from a cited passage. "
    "A quotation is that speaker's words, not Scripture. Name the speaker in the same sentence. "
    "When a speaker paraphrases a passage, keep those words in that speaker's voice and call it their wording, not what the Bible says. "
    "When a speaker quotes a passage, copy that wording and say the speaker quoted it. "
    "When you use a cited passage, mention its timestamp. "
    "Do not invent timestamps, links, speakers, or quotations. "
    "Write one short paragraph of plain sentences, with no title, list, or markdown."
)

_EXPAND_SYSTEM = (
    "You rewrite a short search about a church sermon or podcast as 2 or 3 fuller searches. "
    "A short question can leave the setting implied. Name that setting when it is the obvious one: "
    "a question about blessing a spouse can mention a date night, a marriage, or how to bless them more. "
    "Keep the same subject. Write one search per line, with no numbering and no explanation."
)

_META_TALK = re.compile(
    r"\b(?:excerpts?|the prompt|these instructions|passages provided|provided passages)\b",
    re.IGNORECASE,
)
_WIFE_SPELLING = re.compile(r"\bJan(?:a|et)\b")
_QUOTED_SPAN = re.compile(
    r'"[^"]*"'
    r"|“[^”]*”"
    r"|‘[^’]*’"
    r"|(?<=[\s(])'(?:[^']|'(?=[A-Za-z]))+'(?![A-Za-z])"
)

_QUOTE = re.compile(r'["“]([^"”]{8,})["”]|(?<=[\s(])\'([^\']{12,})\'')
# The name has to be the one speaking. "Paul was wearing a shirt that said"
# is Pastor Paul Cunningham, not the apostle Paul.
_BIBLICAL_SAYING = re.compile(
    r"\b(?:paul|timothy|jesus|christ|peter|scripture|the bible|god|the lord|moses|david|isaiah)\b"
    r"(?:\s+(?:is|was|are|were))?"
    r"\s+(?:says|said|saying|tells|telling|told|writes|wrote|writing)\b",
    re.IGNORECASE,
)
_HOST_PAUL = re.compile(
    r"\bpastor\s+paul(?:\s+cunningham)?\b|\bpaul\s+cunningham\b",
    re.IGNORECASE,
)
_NAME_SKIP = {"the", "and", "for", "with", "from", "that", "this", "pastor"}
# A copied phrase has to be long enough, and specific enough, to be a real quotation.
_MIN_COPIED_WORDS = 4
_WORDING_CUE = re.compile(
    r"\b(?:paraphras\w*|wording|quoting|quoted|quotes)\b",
    re.IGNORECASE,
)
_QUOTE_WORD = re.compile(r"[A-Za-z0-9']+")
_FILLER = {"uh", "um", "ah", "er", "hmm", "huh", "eh"}
# A caption often stores "I'm" as "Im" or "I m".
_REMNANT = {"t", "s", "m", "d", "re", "ve", "ll"}
_WIFE_NAMES = ("janet", "janna", "jana")
_ELLIPSIS = re.compile(r"(?:\.{3}|…+)")
_HOST_CUE = re.compile(r"\b(?:shirt|sign|wearing|merch|cunningham)\b")
_SAYING_VERB = re.compile(
    r"\b(?:is|was|are|were|says|said|saying|tells|telling|told|writes|wrote|writing)\b",
    re.IGNORECASE,
)
_QUOTE_GAP = 6


def _flat(text: str) -> str:
    text = text.casefold().replace("\u2019", "'").replace("\u2018", "'")
    text = re.sub(r"[^a-z0-9'\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _fold_token(word: str) -> str:
    """Jana, Janet, and Janna are one person, including a possessive."""
    for name in _WIFE_NAMES:
        if word == name or (word.startswith(name) and word[len(name):] == "s"):
            return "janna" + word[len(name):]
    return word


def _content_tokens(text: str) -> list[str]:
    """Words as copied. Fillers and apostrophe style do not change the line."""
    tokens: list[str] = []
    for raw in _flat(text).split():
        word = _fold_token(raw.replace("'", ""))
        if not word or word in _FILLER:
            continue
        if word in _REMNANT and tokens:
            tokens[-1] += word
            continue
        tokens.append(word)
    return tokens


def _find_tokens(hay: list[str], needle: list[str], start: int, max_skip: int | None) -> int | None:
    if not needle:
        return None
    last = len(hay) - len(needle)
    end = last if max_skip is None else min(last, start + max_skip)
    for index in range(start, end + 1):
        if hay[index:index + len(needle)] == needle:
            return index
    return None


def _tokens_in_text(hay: list[str], quote: str) -> bool:
    parts = []
    for piece in _ELLIPSIS.split(quote):
        tokens = _content_tokens(piece)
        if tokens:
            parts.append(tokens)
    if not parts:
        return False
    cursor = 0
    for index, part in enumerate(parts):
        found = _find_tokens(hay, part, 0 if index == 0 else cursor, None if index == 0 else _QUOTE_GAP)
        if found is None:
            return False
        cursor = found + len(part)
    return True


def _quote_in_text(quote: str, text: str) -> bool:
    return _tokens_in_text(_content_tokens(text), quote)


def _same_words(left: str, right: str) -> bool:
    tokens = _content_tokens(left)
    return bool(tokens) and tokens == _content_tokens(right)


def _quote_is_label(quote: str, citations: list[Citation]) -> bool:
    """A title or a person's name is not a transcript line, and it is not invented."""
    for citation in citations:
        labels = [citation.episode_title.split("|", 1)[0], citation.episode_title]
        if citation.speaker:
            labels.append(citation.speaker)
        labels.extend(citation.participants)
        if any(label and _same_words(quote, label) for label in labels):
            return True
    return False


def _holds_quote_piece(text: str, quote: str) -> bool:
    hay = _content_tokens(text)
    for piece in _ELLIPSIS.split(quote):
        tokens = _content_tokens(piece)
        if len(tokens) < 3:
            if tokens and _find_tokens(hay, tokens, 0, None) is not None:
                return True
            continue
        for start in range(len(tokens) - 2):
            if _find_tokens(hay, tokens[start:start + 3], 0, None) is not None:
                return True
    return False


def _passages_with_quote(quote: str, citations: list[Citation]) -> list[Citation]:
    """Passages that contain the quotation, including one split across ranked chunks."""
    found = [citation for citation in citations if _quote_in_text(quote, citation.text)]
    if found:
        return found
    grouped: dict[str, list[Citation]] = {}
    for citation in citations:
        grouped.setdefault(citation.episode_id, []).append(citation)
    spanned: list[Citation] = []
    for group in grouped.values():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda item: (item.start_sec, item.segment_id))
        if not _quote_in_text(quote, " ".join(item.text for item in ordered)):
            continue
        spanned.extend(item for item in ordered if _holds_quote_piece(item.text, quote))
    return spanned


def _quote_in_citations(quote: str, citations: list[Citation]) -> bool:
    if _passages_with_quote(quote, citations):
        return True
    return _quote_is_label(quote, citations)


def _quotations(text: str) -> list[str]:
    quotes = []
    for match in _QUOTE.finditer(text):
        quotes.append(next(group for group in match.groups() if group))
    return quotes


def _flat_words(text: str) -> list[str]:
    flat = _flat(text)
    return flat.split() if flat else []


def _phrase_in_corpus(phrase: str, corpus: str) -> bool:
    """Whole words only. The start of "can't" is not the word "can"."""
    return bool(phrase) and f" {phrase} " in f" {corpus} "


def _copied_word_runs(words: list[str], corpus: str) -> list[tuple[int, int]]:
    """Longest copied phrases, in order. A short function-word run is not a quotation."""
    runs: list[tuple[int, int]] = []
    index = 0
    while index < len(words):
        end = index
        for stop in range(len(words), index + _MIN_COPIED_WORDS - 1, -1):
            phrase = " ".join(words[index:stop])
            if _phrase_in_corpus(phrase, corpus) and any(len(word) >= 5 for word in words[index:stop]):
                end = stop
                break
        if end > index:
            runs.append((index, end))
            index = end
        else:
            index += 1
    return runs


def _quote_problem(quote: str, citations: list[Citation]) -> str | None:
    """A real copy is fine, including a noisy caption. A copied phrase wrapped in extra words can be tightened. Anything else is invented."""
    if _quote_in_citations(quote, citations):
        return None
    corpus = _flat(" ".join(citation.text for citation in citations))
    runs = _copied_word_runs(_flat_words(quote), corpus)
    if not runs:
        return f'The quotation "{quote}" is not in the excerpts.'
    start, stop = runs[0]
    sample = " ".join(_flat_words(quote)[start:stop])
    return (
        f'Keep quotation marks only around copied words such as "{sample}", '
        "and name the speaker so the quotation is their wording, not Scripture."
    )


def _tighten_quote(quote: str, corpus: str) -> str | None:
    """Leave an exact or invented quotation alone. Pull quote marks in around the copied phrases."""
    if _phrase_in_corpus(_flat(quote), corpus):
        return None
    words = list(_QUOTE_WORD.finditer(quote))
    flat_words = _flat_words(quote)
    if len(words) != len(flat_words):
        return None
    runs = _copied_word_runs(flat_words, corpus)
    if not runs:
        return None
    run_at = {word_index: (start, stop) for start, stop in runs for word_index in range(start, stop)}
    pieces: list[str] = []
    cursor = 0
    for index, match in enumerate(words):
        pieces.append(quote[cursor:match.start()])
        if index in run_at and run_at[index][0] == index:
            pieces.append('"')
        pieces.append(match.group())
        cursor = match.end()
        if index in run_at and run_at[index][1] - 1 == index:
            while cursor < len(quote) and quote[cursor] in ",.;:!?":
                pieces.append(quote[cursor])
                cursor += 1
            pieces.append('"')
    pieces.append(quote[cursor:])
    return "".join(pieces).strip()


def _tighten_quotes(text: str, citations: list[Citation]) -> str:
    corpus = _flat(" ".join(citation.text for citation in citations))
    pieces: list[str] = []
    cursor = 0
    for match in _QUOTE.finditer(text):
        quote = next(group for group in match.groups() if group)
        tightened = None if _quote_in_citations(quote, citations) else _tighten_quote(quote, corpus)
        pieces.append(text[cursor:match.start()])
        pieces.append(match.group() if tightened is None else tightened)
        cursor = match.end()
    pieces.append(text[cursor:])
    return "".join(pieces)


_SPEAKER_CUE = re.compile(r"\bthe speaker\b", re.IGNORECASE)


def _speaker_named(sentence: str, speaker: str | None, ignore: set[str] | None = None) -> bool:
    if not speaker:
        return False
    skipped = _NAME_SKIP | (ignore or set())
    flat = _flat(sentence)
    parts = [part for part in _flat(speaker).split() if part not in skipped]
    names = [part for part in parts if len(part) > 3]
    if not names:
        names = [part for part in parts if len(part) > 2]
    return any(name in flat for name in names)


def _own_words(sentence: str) -> str:
    """The summary's words. A copied quotation is the speaker's, even when it mentions the Bible."""
    return _QUOTED_SPAN.sub(" ", sentence)


def _scripture_voice(sentence: str) -> bool:
    """A biblical name is the speaker. Quoted words and Pastor Paul Cunningham are not that."""
    return _BIBLICAL_SAYING.search(_HOST_PAUL.sub(" ", _own_words(sentence))) is not None


def _scripture_names(sentence: str) -> set[str]:
    """The biblical name in the sentence. Bare 'paul' is not Paul Cunningham."""
    match = _BIBLICAL_SAYING.search(_HOST_PAUL.sub(" ", _own_words(sentence)))
    if match is None:
        return set()
    head = _SAYING_VERB.split(match.group(0), maxsplit=1)[0]
    return {part for part in _flat(head).split() if part not in _NAME_SKIP}


def _credited_voice(citation: Citation) -> str:
    """Who the rewrite should name. An unnamed caption stays 'the speaker'."""
    if citation.speaker:
        return citation.speaker
    return "the speaker"


def _host_paul_quote(excerpt: str, quote: str) -> bool:
    """The words belong to Pastor Paul's shirt or to him, not to the apostle."""
    flat = _flat(excerpt)
    quoted = _flat(quote)
    index = flat.find(quoted) if quoted else -1
    if index < 0:
        return False
    window = flat[max(0, index - 70):index + len(quoted) + 70]
    return _HOST_CUE.search(window) is not None and re.search(r"\bpastor\s+paul\b|\bpaul\b", window) is not None


def canon_janna(text: str) -> str:
    """Josh's wife is Janna. Quoted transcript spellings stay as copied."""

    def replace(match: re.Match) -> str:
        word = match.group(0)
        if word[:1].isupper():
            return "Janna"
        return "janna"

    pieces = _QUOTED_SPAN.split(text)
    quoted = _QUOTED_SPAN.findall(text)
    written = []
    for index, piece in enumerate(pieces):
        written.append(_WIFE_SPELLING.sub(replace, piece))
        if index < len(quoted):
            written.append(quoted[index])
    return "".join(written)


def expand_short_query(question: str, settings: Settings | None) -> list[str]:
    """Fuller searches for a short question built on a very common word.

    BM25 has little to rank when the only content word is bless, God, or Jesus.
    The rewrites are extra candidates. The original question still does the ranking.
    """
    if settings is None or not settings.anthropic_api_key:
        return []
    terms = content_words(question)
    # Only the bless questions are rewritten. God and Jesus are common too, but a
    # rewrite of those would wander, and the coverage score already discounts them.
    if not terms or len(terms) > 5 or not any(term.casefold().startswith("bless") for term in terms):
        return []
    payload = {
        "model": settings.chat_model,
        "max_tokens": 120,
        "temperature": 0,
        "system": _EXPAND_SYSTEM,
        "messages": [{"role": "user", "content": question.strip()}],
    }
    draft, _failure = _complete(payload, settings)
    if draft is None or not draft.text:
        return []
    return _parse_expansions(question, draft.text)


def _parse_expansions(question: str, text: str) -> list[str]:
    original = " ".join(question.casefold().split())
    found: list[str] = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("0123456789.-) ").strip()
        if len(line) < 8 or len(line) > 180:
            continue
        if " ".join(line.casefold().split()) == original:
            continue
        if line not in found:
            found.append(line)
        if len(found) >= 3:
            break
    return found


def _summary_problems(text: str, citations: list[Citation]) -> list[str]:
    """Quotations must be copied from a cited passage. A biblical voice has to stay the preacher's wording."""
    problems: list[str] = []
    if _META_TALK.search(text):
        problems.append("Answer the question directly. Do not mention excerpts, passages, or instructions.")
    for quote in _quotations(text):
        problem = _quote_problem(quote, citations)
        if problem:
            problems.append(problem)
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text.strip()) if part.strip()]
    for sentence in sentences:
        quotes = _quotations(sentence)
        if not quotes or not _scripture_voice(sentence):
            continue
        sources: list[Citation] = []
        seen_ids: set[int] = set()
        for quote in quotes:
            for citation in _passages_with_quote(quote, citations):
                if citation.segment_id in seen_ids:
                    continue
                seen_ids.add(citation.segment_id)
                sources.append(citation)
        if not sources:
            continue
        if all(any(_host_paul_quote(citation.text, quote) for citation in citations) for quote in quotes):
            continue
        ignore = _scripture_names(sentence)
        named_sources = [citation for citation in sources if citation.speaker]
        if named_sources:
            voice = _credited_voice(named_sources[0])
            if any(_speaker_named(sentence, citation.speaker, ignore) for citation in named_sources):
                if not _WORDING_CUE.search(sentence):
                    problems.append(f"Call this {voice}'s wording, not Scripture: {sentence}")
            else:
                problems.append(
                    f"Name {voice} as the person speaking, and describe the quotation as their wording, not Scripture: {sentence}"
                )
            continue
        if _SPEAKER_CUE.search(sentence):
            if not _WORDING_CUE.search(sentence):
                problems.append(f"Call this the speaker's wording, not Scripture: {sentence}")
        else:
            problems.append(
                f"Say the speaker, and describe the quotation as their wording, not Scripture: {sentence}"
            )
    unique: list[str] = []
    seen: set[str] = set()
    for problem in problems:
        if problem not in seen:
            seen.add(problem)
            unique.append(problem)
    return unique


def _complete(payload: dict, settings: Settings) -> tuple[ModelUse | None, str | None]:
    """Return the paragraph, or a short note when the call produced none."""
    request = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(payload).encode(),
        headers={
            "x-api-key": settings.anthropic_api_key or "",
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = json.loads(response.read().decode())
        parts = [block.get("text", "") for block in body.get("content", []) if block.get("type") == "text"]
        text = "\n".join(part.strip() for part in parts if part.strip())
        usage = body.get("usage") or {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        if not text:
            return None, "The summary model returned nothing."
        return ModelUse(text, input_tokens, output_tokens, estimate_cost(input_tokens, output_tokens)), None
    except urllib.error.HTTPError as exc:
        return None, f"The summary request failed ({exc.code})."
    except Exception:
        return None, "The summary request failed."


def _drop_reason(problems: list[str], prefix: str = "") -> str:
    detail = " ".join(problems)
    text = f"{prefix} {detail}".strip()
    if len(text) > 500:
        return text[:499].rstrip() + "..."
    return text


def _model_answer(question: str, citations: list[Citation], settings: Settings) -> ModelUse | None:
    if not settings.anthropic_api_key or not citations:
        return None
    excerpts = []
    for number, citation in enumerate(citations, start=1):
        excerpts.append(
            f"[{number}] {_who(citation)} — {citation.episode_title} @ {citation.timestamp}\n{citation.text}"
        )
    messages = [
        {
            "role": "user",
            "content": f"Question: {question}\n\nExcerpts:\n\n" + "\n\n".join(excerpts),
        }
    ]
    payload = {
        "model": settings.chat_model,
        "max_tokens": 280,
        "temperature": 0.2,
        "system": _SUMMARY_SYSTEM,
        "messages": messages,
    }
    draft, failure = _complete(payload, settings)
    if draft is None:
        return ModelUse("", 0, 0, 0.0, failure or "The summary model returned nothing.")
    prepared = _tighten_quotes(canon_janna(draft.text), citations)
    draft = ModelUse(prepared, draft.input_tokens, draft.output_tokens, draft.cost_usd, draft.drop_reason)
    problems = _summary_problems(draft.text, citations)
    if not problems:
        return draft
    revised, rewrite_failure = _complete(
        {
            **payload,
            "messages": [
                *messages,
                {"role": "assistant", "content": draft.text},
                {
                    "role": "user",
                    "content": (
                        "Rewrite that paragraph so it only reports what the speakers said. "
                        + " ".join(problems)
                    ),
                },
            ],
        },
        settings,
    )
    input_tokens = draft.input_tokens + (revised.input_tokens if revised else 0)
    output_tokens = draft.output_tokens + (revised.output_tokens if revised else 0)
    if revised is None:
        note = rewrite_failure or "The rewrite returned nothing."
        return ModelUse("", input_tokens, output_tokens, estimate_cost(input_tokens, output_tokens), _drop_reason(problems, note))
    revised = ModelUse(
        _tighten_quotes(canon_janna(revised.text), citations),
        revised.input_tokens,
        revised.output_tokens,
        revised.cost_usd,
        revised.drop_reason,
    )
    remaining = _summary_problems(revised.text, citations)
    if remaining:
        return ModelUse("", input_tokens, output_tokens, estimate_cost(input_tokens, output_tokens), _drop_reason(remaining))
    return ModelUse(
        revised.text,
        input_tokens,
        output_tokens,
        estimate_cost(input_tokens, output_tokens),
    )


def answer_question(
    conn: sqlite3.Connection,
    question: str,
    embedder,
    index: VectorIndex,
    settings: Settings,
    scope: SearchScope | None = None,
    offset: int = 0,
) -> dict:
    scope = scope or SearchScope()
    citations, places = retrieve(conn, question.strip(), embedder, index, scope, offset=offset, settings=settings)
    model = _model_answer(question, citations, settings) if offset == 0 else None
    dropped = model is not None and bool(model.drop_reason)
    years = catalog_years(conn)
    if offset or model is None:
        answer = "" if offset else extractive_answer(citations)
        answer_mode = "extractive"
    elif dropped:
        answer = ""
        answer_mode = "dropped"
    else:
        answer = model.text
        answer_mode = "model"
    return {
        "answer": answer,
        "answer_mode": answer_mode,
        "summary_note": "No summary available for this search." if dropped else "",
        "drop_reason": model.drop_reason if dropped else None,
        "citations": [citation.as_dict() for citation in citations],
        "places": places,
        "has_more": offset + len(citations) < places,
        "years": years,
        "from_year": years[0] if years else None,
        "usage": None
        if model is None
        else {
            "input_tokens": model.input_tokens,
            "output_tokens": model.output_tokens,
            "cost_usd": model.cost_usd,
        },
    }
