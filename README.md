# LP Buddy

Search Lakepointe Church sermons and Live Free episodes, then open the moment on YouTube.

The app indexes weekend sermons and Live Free episodes from 2025 on. Ask a question, read a short answer with quotations, and follow each quotation to that timestamp on the church's public video. It does not republish the audio.

![Screenshot of the search page](docs/screenshot.png)

Replace `docs/screenshot.png` with a picture of the search page.

## Stack

Python, FastAPI, SQLite, and Docker. The page is static HTML. Embeddings run locally. Transcription uses YouTube captions, or faster-whisper on this machine when captions are blocked.

## How AI is used

Search finds passages with local embeddings and keywords. It does not send the catalog to a model to search. If `ANTHROPIC_API_KEY` is set, Claude writes a short summary of the passages already found. Without that key, the page shows the quotations only. Speech-to-text is optional (`DEEPGRAM_API_KEY` or `ASSEMBLYAI_API_KEY`).

## Live

https://lp.heykam.com

## Run locally

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
.\.venv\Scripts\python.exe -m app.cli sync
.\.venv\Scripts\python.exe -m app.cli serve
```

Open http://127.0.0.1:8000. `.env.example` lists every setting with blank secrets. Leave the keys blank to run search with captions and quotations only.

## Status

Private proof of concept. Lakepointe Church has not been asked for permission, and none has been given. A shared access code limits who can search. Spanish display is planned and not built. The sermon catalog and the search log stay in `data/` and are not in this repository.

## Content and licenses

The code in this repository is under the MIT license. Sermons, transcripts, and audio belong to Lakepointe Church, are not in this repo, and are not covered by the MIT license.
