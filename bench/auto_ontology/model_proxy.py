"""OpenAI-compatible proxy that serves NVIDIA Auto Ontology's model calls for the benchmark.

- chat completions go to Claude through `claude -p` (no settings, MCP or tools), the same
  model governed-ontology uses; json_schema and forced tool calls become --json-schema
- embeddings and rerank use the local BGE-M3 server (bge_m3_server.py, port 8898): 1024-d
  vectors zero-padded to Auto Ontology's 2048-d column, which leaves cosine unchanged
- every call is appended to AO_CALL_LOG as one JSON line; run_auto_ontology.sh counts
  the "chat" lines to report LLM calls

    uv run --no-project -p 3.12 --with httpx --with numpy python bench/auto_ontology/model_proxy.py
Listens on 127.0.0.1:8899.
"""
import json, os, re, time, threading, pathlib, subprocess, tempfile, uuid
import httpx, numpy as np
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
LOG = pathlib.Path(os.environ.get("AO_CALL_LOG", "ao_calls.jsonl"))
CWD = tempfile.mkdtemp(prefix="ao-claude-")  # an empty directory: no project files reach the model
lock = threading.Lock()
cli = httpx.Client(timeout=180)


def log(**kw):
    with lock, LOG.open("a") as f:
        f.write(json.dumps(dict(kw, t=round(time.time(), 1)), ensure_ascii=False) + "\n")


def embed(texts):
    r = cli.post("http://127.0.0.1:8898/embed", json={"input": texts}, timeout=900)
    r.raise_for_status()
    v = np.asarray(r.json()["data"], dtype=np.float32)
    v = np.pad(v, ((0, 0), (0, 2048 - v.shape[1])))
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return "" if content is None else str(content)


def build_prompt(messages):
    system, turns = [], []
    for m in messages:
        role = m.get("role")
        if role in ("system", "developer"):
            system.append(_text(m.get("content")))
        elif role == "tool":
            turns.append(f"[TOOL RESULT]\n{_text(m.get('content'))}")
        elif role == "assistant":
            t = _text(m.get("content"))
            if m.get("tool_calls"):
                t += "\n" + json.dumps(m["tool_calls"], ensure_ascii=False)
            turns.append(f"[ASSISTANT]\n{t}")
        else:
            turns.append(f"[USER]\n{_text(m.get('content'))}")
    if len(turns) == 1 and turns[0].startswith("[USER]\n"):
        turns = [turns[0][len("[USER]\n"):]]
    return "\n\n".join(system), "\n\n".join(turns)


def _clean_schema(s):
    """Drop OpenAI strict-mode keys that claude --json-schema does not take."""
    if isinstance(s, dict):
        return {k: _clean_schema(v) for k, v in s.items() if k not in ("strict",)}
    if isinstance(s, list):
        return [_clean_schema(x) for x in s]
    return s


def run_claude(system, prompt, schema=None):
    cmd = ["claude", "-p", "--model", MODEL, "--no-session-persistence", "--setting-sources", "",
           "--strict-mcp-config", "--tools", "", "--output-format", "json",
           "--system-prompt", (system or "You are a helpful assistant.") + "\n\nAnswer directly. Do not ask questions back."]
    if schema is not None:
        cmd += ["--json-schema", json.dumps(_clean_schema(schema))]
    p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=CWD, timeout=600)
    d = json.loads(p.stdout)
    if d.get("is_error") or d.get("terminal_reason") not in (None, "completed"):
        raise RuntimeError(f"claude error: {d.get('terminal_reason')} {str(d.get('result'))[:200]}")
    return d


def extract_json(s):
    s = s.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.S)
    if m:
        s = m.group(1).strip()
    i = min([x for x in (s.find("{"), s.find("[")) if x >= 0], default=-1)
    return s[i:] if i > 0 else s


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._send(200, {"object": "list", "data": [{"id": "openai/claude", "object": "model"}]})

    def chat(self, body):
        system, prompt = build_prompt(body.get("messages", []))
        rf = body.get("response_format") or {}
        tools = body.get("tools") or []
        tc = body.get("tool_choice")
        mode, schema, fn = "text", None, None
        if rf.get("type") == "json_schema":
            mode, schema = "json_schema", (rf.get("json_schema") or {}).get("schema")
        elif rf.get("type") == "json_object":
            mode = "json_object"
            system += "\n\nRespond with a single JSON object only, no prose."
        elif tools:
            if isinstance(tc, dict) and tc.get("function"):
                fn = tc["function"]["name"]
            elif len(tools) == 1 and tc not in ("none",):
                fn = tools[0]["function"]["name"]
            if fn:
                mode = "tool"
                schema = next(t["function"].get("parameters") for t in tools if t["function"]["name"] == fn)
        d = run_claude(system, prompt, schema)
        u = d.get("usage", {})
        out = d.get("structured_output")
        msg = {"role": "assistant", "content": None}
        finish = "stop"
        if mode == "tool":
            args = out if out is not None else json.loads(extract_json(d.get("result") or "{}"))
            msg["tool_calls"] = [{"id": "call_" + uuid.uuid4().hex[:12], "type": "function",
                                  "function": {"name": fn, "arguments": json.dumps(args, ensure_ascii=False)}}]
            finish = "tool_calls"
        elif mode == "json_schema":
            msg["content"] = json.dumps(out, ensure_ascii=False) if out is not None else extract_json(d.get("result") or "")
        elif mode == "json_object":
            msg["content"] = extract_json(d.get("result") or "")
        else:
            msg["content"] = d.get("result") or ""
        pt = (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
        log(kind="chat", mode=mode, s=d.get("duration_ms", 0) / 1000, pt=pt, ct=u.get("output_tokens"), usd=d.get("total_cost_usd"))
        return {"id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion", "created": int(time.time()),
                "model": body.get("model"), "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                "usage": {"prompt_tokens": pt, "completion_tokens": u.get("output_tokens") or 0,
                          "total_tokens": pt + (u.get("output_tokens") or 0)}}

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        t = time.time()
        try:
            if self.path.endswith("/chat/completions"):
                self._send(200, self.chat(body))
            elif self.path.endswith("/embeddings"):
                inp = body["input"]
                inp = [inp] if isinstance(inp, str) else inp
                inp = [x.split(": ", 1)[1] if x.startswith(("query: ", "passage: ")) else x for x in inp]
                v = embed(inp)
                log(kind="embed", n=len(inp), s=round(time.time() - t, 2))
                self._send(200, {"object": "list", "model": body.get("model"),
                                 "data": [{"object": "embedding", "index": i, "embedding": e.tolist()} for i, e in enumerate(v)],
                                 "usage": {"prompt_tokens": 0, "total_tokens": 0}})
            elif self.path.endswith("/rerank"):
                q = embed([body["query"]])[0]
                d = embed(body["documents"])
                log(kind="rerank", n=len(body["documents"]), s=round(time.time() - t, 2))
                self._send(200, {"results": [{"index": i, "relevance_score": x} for i, x in enumerate((d @ q).tolist())]})
            else:
                self._send(404, {"error": self.path})
        except Exception as e:  # noqa: BLE001
            log(kind="error", path=self.path, err=str(e)[:400])
            self._send(500, {"error": {"message": str(e)[:400]}})


ThreadingHTTPServer(("127.0.0.1", 8899), H).serve_forever()
