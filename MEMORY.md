# LP Buddy memory

Decisions recorded so later work can follow them. This file is part of the repo.

## Spanish

Decided October 2026. Not built yet.

Spanish is a display language on top of the English catalog. The index, transcripts, embeddings, and sync job stay English. Passages, titles, and chapter names are translated when someone views them, then saved. The back catalog is not translated in advance.

### Page

Search and Browse share one string list. A header control offers English and Spanish, and the browser remembers the choice. The page language is `es` when Spanish is selected. Dates and counts use that locale.

Strings to move include the ones the scripts write, not only the HTML: the imprint, placeholders, search labels, show and time filters, “Sermon”, the week heading, empty and error lines, “View this on YouTube”, and the speaker-correction control. The Spanish imprint is written by hand. Browse uses the same list for its filters, counts, and empty state.

Admin stays English. Each request from Search and Browse sends `lang`. English sends nothing new and behaves as it does now.

### Cache

A table on the catalog database, added the same way `app/db.py` already adds columns. Each row is the language, a hash of the original text, and the Spanish. Hashing the source means a re-transcribed passage or a retitled episode does not reuse a stale translation.

A small module calls the Anthropic key already used for summaries. It translates a batch, stores the rows, and returns them. No separate translation vendor. If the key is missing, the Spanish chrome still switches, and passages stay in English with a short note that translation is unavailable.

The passage prompt translates what the speaker said and keeps names as they are. It does not replace a Scripture quote or paraphrase with a published Spanish Bible.

### Search

`POST /api/ask` takes `lang`. A Spanish question is translated to English first, and that English line is cached, so “more places” retrieves against the same wording and the same ranking. Retrieval in `answer_question` still runs on English. Keyword search and `bge-small-en` stay as they are.

The summary call uses the same excerpts and the same attribution rules, plus one instruction: write the paragraph in Spanish, and do not use quotation marks. The checker in `app/answer.py` compares quotes with the English excerpt, so a Spanish answer that quotes would be dropped. For Spanish, that checker only rejects quotation marks. The passage card carries the wording and is marked as a translation. The YouTube link stays the source of what was said.

Citation text and episode titles on those cards come through the cache. The heading stays the question the person typed. Highlighting uses that Spanish question against the Spanish passage.

The activity log, through `_ensure_activity_columns`, records `lang` and the English query beside the original question. The CSV export includes both. Token cost for that search includes the translation calls.

### Home and browse

`/api/recent` and `/api/catalog` take the same `lang`. In Spanish, episode titles on those payloads are translated through the cache, and so are Live Free chapter titles on the week list. A catalog page is about fifty titles, translated once. Speaker names are not translated.

### Cost

Claude Haiku is the model, about $1 per million input tokens and $5 per million output tokens. A Spanish question translated to English is well under a cent. The Spanish answer costs about the same as an English answer. The first view of a screen of passages is about one cent, then cached. Titles and chapters are fractions of a cent the first time.

A full transcript backfill is the costly version and is out of scope. A spoken hour is roughly 50,000 characters. Haiku would be about $0.15–0.25 an hour. Google Translate and DeepL are about $20 per million characters, about $1 an hour. DeepL is the better dedicated translator if a second vendor is ever wanted, because it stays more literal. A third language reuses this cache and prompt, plus another column of UI strings.

### Left for later

A Spanish keyword index, a multilingual embedding model, and a job that translates every stored passage. Those remove the English hop. They are not part of the first build.

## Transcription

Recorded October 2026 from the indexed catalog and [Deepgram’s pay-as-you-go prices](https://deepgram.com/pricing). Local faster-whisper is what sync uses when YouTube captions are blocked. It costs nothing. Deepgram Nova-3 pre-recorded is the paid path already wired in `app/transcribe.py`. Speaker labels are turned on for Live Free only. Sermons take the preacher from the title.

The rate is $0.0043 a minute, $0.26 an hour. Diarization is included on pre-recorded audio, so Live Free speaker labels do not add a charge. A sermon averages 44 minutes, about 19¢. Live Free averages about an hour and a half, about 37¢. A two-hour episode is about 50–55¢. A week of one sermon and two long podcasts is about $1.20.

The indexed 2025–2026 catalog is about 230 hours, about $60. A new Deepgram account includes $200 of credit, enough to replace that archive a few times. AssemblyAI is the other key the app accepts. Use the same order of cost when planning that vendor.
