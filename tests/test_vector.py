"""Vector similarity signal: embedders, texts and scores (no database)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from governed_ontology import vector


def test_hash_embedder_is_deterministic_and_normalized():
    e = vector.HashEmbedder()
    a, b = e.embed(["table orders. column cust no.", "table orders. column cust no."])
    assert a == b
    assert abs(sum(x * x for x in a) - 1) < 1e-9
    assert e.embed([""])[0] == [0.0] * e.dim


def test_hash_similarity_ranks_related_names_higher():
    e = vector.HashEmbedder()
    child, good, bad = e.embed([vector.name_text("orders", "cust_no"),
                                vector.name_text("customer", "no"), vector.name_text("warehouse", "bin")])
    assert vector.cosine(child, good) > vector.cosine(child, bad)


def test_shape_and_value_text():
    assert vector.shape("AB1234") == "AA99"
    assert vector.shape("x-7") == "A-9"
    assert vector.shape("부서01") == "AA99"
    t = vector.value_text("S", ["A0012", "A0013", "B0201"])
    assert "3 distinct" in t and "length 5 to 5" in t and "A99" in t and "A0012" in t
    assert vector.value_text("N", []) == "type N. no values"
    long = vector.value_text("S", ["x" * 50])
    assert "x" * vector.SAMPLE_CHARS in long and "x" * (vector.SAMPLE_CHARS + 1) not in long


def test_name_text_splits_words_and_keeps_comment():
    assert vector.name_text("tb_dept", "parent_cd", "상위 부서") == "table tb dept. column parent cd. 상위 부서"


def test_score_is_mean_of_parts():
    a = vector.Side([1.0, 0.0], [0.0, 1.0])
    b = vector.Side([1.0, 0.0], [1.0, 0.0])
    s = vector.score(a, b)
    assert (s.similarity, s.name_similarity, s.value_similarity) == (0.5, 1.0, 0.0)


def test_embed_sides_batches_both_texts():
    calls = []

    class Fake:
        name = "fake"

        def embed(self, texts):
            calls.append(list(texts))
            return [[float(i)] for i in range(len(texts))]

    sides = vector.embed_sides(Fake(), {("t", "a"): ("n1", "v1"), ("t", "b"): ("n2", "v2")})
    assert calls == [["n1", "v1", "n2", "v2"]]
    assert sides[("t", "b")].name_vec == [2.0] and sides[("t", "b")].value_vec == [3.0]
    assert vector.embed_sides(Fake(), {}) == {}


def test_make_embedder_forms():
    assert vector.make_embedder("hash").name == "hash"
    h = vector.make_embedder("http://gpu:8080#bge-m3")
    assert h.url == "http://gpu:8080/v1/embeddings" and h.model == "bge-m3" and h.name == "http:bge-m3"
    assert vector.make_embedder("https://x/v1/embeddings").url == "https://x/v1/embeddings"
    with pytest.raises(ValueError):
        vector.make_embedder("openai")


def test_st_embedder_needs_extra(monkeypatch):
    import builtins

    real = builtins.__import__

    def no_st(name, *a, **k):
        if name.startswith("sentence_transformers"):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_st)
    with pytest.raises(RuntimeError, match="pip install sentence-transformers"):
        vector.make_embedder("st:some/model")


def test_http_embedder_talks_openai_format():
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body))
            data = [{"index": i, "embedding": [3.0, 4.0]} for i in reversed(range(len(body["input"])))]
            out = json.dumps({"data": data}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        e = vector.HttpEmbedder(f"http://127.0.0.1:{srv.server_port}", "m", batch=2)
        out = e.embed(["a", "b", "c"])
    finally:
        srv.shutdown()
    assert out == [[0.6, 0.8]] * 3
    assert [p for p, _ in seen] == ["/v1/embeddings", "/v1/embeddings"]
    assert seen[0][1] == {"input": ["a", "b"], "model": "m"}
