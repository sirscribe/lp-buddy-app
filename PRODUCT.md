# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Congregants of Lakepointe Church, a large church in Rockwall, Texas. They use LP Buddy in two normal situations: on a phone, often right after an episode or a Sunday, and at a desk while studying or preparing for a group. The page has to work well in both. Their job is to find what was said in the church's podcast and weekend sermons, read a short answer, and watch the moments that support it.

## Product Purpose

Give those congregants search across current and past Live Free episodes and weekend sermons. A successful visit ends with a short written answer, then the moments to watch. The project is a private proof of concept. Lakepointe Church has not been asked for permission, and none has been given.

## Positioning

Search is grounded in Lakepointe's own episodes. Answers quote the transcript and link to the timestamp on the church's public YouTube video. The app does not republish the audio. Speakers' views are their own. Only Scripture is God-breathed and authoritative.

## Operating Context

Live Free is the church's popular podcast. Weekend sermons are messages from the same church, published as their own podcast. From 2025 on, both are one catalog. New episodes are picked up on a daily check.

The homepage shows episodes released in the last 7 days. Live Free videos usually include producer-written chapters with timestamps. Weekend sermons often do not. Search covers the whole catalog, not only the recent week.

People arrive with a topic in mind, or from a recent episode, and leave by opening YouTube at a specific moment.

## Capabilities and Constraints

Shipped today: one Python server and one web page. Search returns citations with speaker, show, date, and a YouTube timestamp. A written answer is produced when a model key is configured. Recent Live Free episodes can list topical chapters linked to those timestamps. Cold opens, previews, giveaways, and closing prayers are left off that list. Speaker labels on a citation can be corrected.

Access must stay limited to people who were given it until the church grants permission. The gate itself is not built yet.

The current intro mentions only Live Free. That sentence is now behind the decision: sermons and Live Free are one catalog on the page.

Undecided: the exact access mechanism.

Spanish is decided and not built. It is a display language on the English catalog: the page, the written answer, and the passages on screen are translated when viewed and then cached. The back catalog is not translated ahead of time. The plan is in `MEMORY.md`.

## Brand Commitments

The name is LP Buddy.

Color is mostly black, white, and gray, with #F04B28 as the accent.

Type, shared with the related Biblefish project: Archivo ExtraBold for headings; Archivo Regular for body and UI; Archivo Medium, uppercase and tracked, for labels; Literata Regular for the written answer and transcript passages; Literata Italic for Scripture quotes. Chapter lines use Archivo.

The page must keep a plain statement that this is a private proof of concept, that the church has not given permission, that the views are the speakers' own, and that only Scripture is God-breathed and authoritative.

## Evidence on Hand

The catalog, transcripts, and embeddings are in `data/lp.sqlite`. Searches and link clicks are in `data/activity.sqlite`, so replacing the catalog does not replace the log. Episode video ids and Live Free chapter lists are stored with those episodes. Podcast show notes and YouTube descriptions are the sources for topics and chapters.

There is no church permission, no endorsement, and no license to republish audio or to invent quotes, attendance, or testimonials.

## Product Principles

One catalog. Weekend sermons and Live Free are the same search, not two products.

Answer, then the moment. The written reply leads. The timestamp is how the reader checks it.

Phone and desk are both normal. Neither layout is a reduced version of the other.

Scripture outranks the speaker. A pastor's sentence is evidence of what was said, not an authority claim.

Private until permission. People who were not given access do not get in.

## Accessibility & Inclusion

The same tasks must be completable on a phone and at a desk: search, read the answer, and open a moment. Body text stays readable and controls stay usable with a thumb.
