"""Local embeddings, with an OpenAI option when a key is configured."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

LOCAL_MODEL = "BAAI/bge-small-en-v1.5"
OPENAI_MODEL = "text-embedding-3-small"


class LocalEmbedder:
    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self._model = None

    @property
    def name(self) -> str:
        return LOCAL_MODEL

    def _load(self):
        if self._model is None:
            from fastembed import TextEmbedding

            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._model = TextEmbedding(LOCAL_MODEL, cache_dir=str(self.cache_dir))
        return self._model

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._load().embed([f"passage: {text}" for text in texts])
        return [vector.tolist() for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        vector = next(iter(self._load().embed([f"query: {text}"])))
        return vector.tolist()


class OpenAIEmbedder:
    def __init__(self, api_key: str, model: str = OPENAI_MODEL):
        self.api_key = api_key
        self.model = model

    @property
    def name(self) -> str:
        return self.model

    def _embed(self, texts: list[str]) -> list[list[float]]:
        request = urllib.request.Request(
            "https://api.openai.com/v1/embeddings",
            data=json.dumps({"model": self.model, "input": texts}).encode(),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode())
        ordered = sorted(payload["data"], key=lambda item: item["index"])
        return [item["embedding"] for item in ordered]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts) if texts else []

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text])[0]


def build_embedder(provider: str, cache_dir: Path, openai_api_key: str | None):
    if provider == "openai":
        if not openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required when EMBED_PROVIDER=openai")
        return OpenAIEmbedder(openai_api_key)
    return LocalEmbedder(cache_dir)
