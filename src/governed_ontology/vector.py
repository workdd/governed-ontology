"""Vector similarity as a local, LLM-free signal for relation candidates.

For a type-compatible (child column, parent key) pair that no naming rule covers, both sides
are described in two short texts, a name text and a value text, and embedded by a model that
runs locally (or on a server the operator runs). The most similar parent keys of each column
become ``vector`` candidates; :func:`governed_ontology.infer.infer` then measures their value
containment like any other candidate and keeps only those above the threshold. Similarity picks
what to check, containment decides, a person approves the spec version.

Embedders (``--vector-model``):

* ``hash`` (default): built in. Hashed character 3-grams; deterministic, no download, no meaning.
* ``st:<name or path>``: sentence-transformers on this machine (CUDA when present).
* ``http://...`` / ``https://...``: an OpenAI-compatible ``/v1/embeddings`` endpoint.

Texts and vectors stay in memory for one run; nothing is stored.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.request
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

DEFAULT_MODEL = "hash"
SUGGESTED_ST_MODEL = "intfloat/multilingual-e5-small"
SAMPLE_VALUES = 8  # of those, shown in the value text
SAMPLE_CHARS = 20


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def _normalize(v: Sequence[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n else [0.0 for _ in v]


class HashEmbedder:
    """Character 3-grams of the lowercased text, hashed into ``dim`` buckets."""

    name = "hash"

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * self.dim
            for word in re.findall(r"\S+", t.lower()):
                w = f" {word} "
                for i in range(len(w) - 2):
                    h = int.from_bytes(hashlib.blake2b(w[i:i + 3].encode(), digest_size=4).digest(), "big")
                    v[h % self.dim] += 1.0
            out.append(_normalize(v))
        return out


class SentenceTransformerEmbedder:
    def __init__(self, model: str) -> None:
        try:
            from sentence_transformers import SentenceTransformer  # noqa: PLC0415
        except ImportError as e:
            raise RuntimeError("--vector-model st:... needs sentence-transformers in the same environment: "
                               "pip install sentence-transformers") from e
        self.name = f"st:{model}"
        self._model = SentenceTransformer(model)
        # e5 models expect a prefix; symmetric comparison uses "query: " on both sides
        self._prefix = "query: " if "e5" in model.lower() else ""

    def embed(self, texts: list[str]) -> list[list[float]]:
        vecs = self._model.encode([self._prefix + t for t in texts], normalize_embeddings=True,
                                  batch_size=64, show_progress_bar=False)
        return [list(map(float, v)) for v in vecs]


class HttpEmbedder:
    """An OpenAI-compatible embeddings endpoint the operator runs (text-embeddings-inference, vLLM)."""

    def __init__(self, url: str, model: str = "", batch: int = 64, timeout: float = 120) -> None:
        self.url = url.rstrip("/")
        if not self.url.endswith("/embeddings"):
            self.url += "/v1/embeddings"
        self.model = model
        self.batch = batch
        self.timeout = timeout
        self.name = f"http:{model}" if model else "http"

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch):
            body = {"input": texts[i:i + self.batch]}
            if self.model:
                body["model"] = self.model
            req = urllib.request.Request(self.url, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 - operator's URL
                data = json.load(r)["data"]
            out += [_normalize(d["embedding"]) for d in sorted(data, key=lambda d: d["index"])]
        return out


def make_embedder(spec: str) -> Embedder:
    """``hash``, ``st:<model>``, or ``http(s)://host[:port][/v1/embeddings][#model]``."""
    if spec == "hash":
        return HashEmbedder()
    if spec.startswith("st:"):
        return SentenceTransformerEmbedder(spec[3:] or SUGGESTED_ST_MODEL)
    if spec.startswith(("http://", "https://")):
        url, _, model = spec.partition("#")
        return HttpEmbedder(url, model)
    raise ValueError(f"unknown --vector-model {spec!r}: use hash, st:<model> or http(s)://...")


def shape(value: str) -> str:
    """Letters become A, digits 9, runs of the same class collapse to two (``AB1234`` -> ``AA99``)."""
    s = re.sub(r"[^\W\d_]", "A", value)
    s = re.sub(r"\d", "9", s)
    return re.sub(r"(.)\1{2,}", r"\1\1", s)


def value_text(category: str, values: list[str]) -> str:
    """A profile of a column's distinct values: type, count, lengths, common shapes, samples."""
    if not values:
        return f"type {category}. no values"
    lens = [len(v) for v in values]
    shapes = Counter(shape(v) for v in values).most_common(3)
    samples = ", ".join(v[:SAMPLE_CHARS] for v in values[:SAMPLE_VALUES])
    return (f"type {category}. {len(values)} distinct. length {min(lens)} to {max(lens)}. "
            f"shapes {' '.join(s for s, _ in shapes)}. values {samples}")


def name_text(table: str, column: str, comment: str = "") -> str:
    words = lambda s: re.sub(r"[_\-.]+", " ", s).strip()  # noqa: E731
    out = f"table {words(table)}. column {words(column)}."
    return f"{out} {comment}" if comment else out


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))  # vectors are normalized


@dataclass
class Side:
    """One column to compare: its name vector and value vector."""
    name_vec: list[float]
    value_vec: list[float]


@dataclass
class Score:
    similarity: float
    name_similarity: float
    value_similarity: float


def score(a: Side, b: Side) -> Score:
    n, v = cosine(a.name_vec, b.name_vec), cosine(a.value_vec, b.value_vec)
    return Score(round((n + v) / 2, 4), round(n, 4), round(v, 4))


def embed_sides(embedder: Embedder, texts: dict[tuple[str, str], tuple[str, str]]) -> dict[tuple[str, str], Side]:
    """Embed (name text, value text) per (table, column) in one batch."""
    keys = list(texts)
    flat = [t for k in keys for t in texts[k]]
    vecs = embedder.embed(flat) if flat else []
    return {k: Side(vecs[2 * i], vecs[2 * i + 1]) for i, k in enumerate(keys)}
