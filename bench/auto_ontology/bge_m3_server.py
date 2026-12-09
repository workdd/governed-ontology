"""Local BGE-M3 embedding server for model_proxy.py.

    uv run --no-project -p 3.12 --with sentence-transformers --with torch python bge_m3_server.py
POST /embed {"input": [...]} -> {"data": [[1024 floats], ...]} (normalized dense vectors)
"""
import json
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

from sentence_transformers import SentenceTransformer

model = SentenceTransformer("BAAI/bge-m3")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        v = model.encode(body["input"], batch_size=32, normalize_embeddings=True)
        b = json.dumps({"data": v.tolist()}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


ThreadingHTTPServer(("127.0.0.1", 8898), H).serve_forever()
