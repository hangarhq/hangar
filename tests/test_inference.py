"""Passerelle d'inférence : catalogue, relais (normal et en flux), budget, et rien du contenu n'est stocké."""
import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import microvm_api as api
from test_http import call, server  # noqa: F401  (fixture)

SECRET = "contenu-tres-secret-du-client"
SEEN = []


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        assert self.path == "/v1/models"
        self._json(200, {"data": [
            {"id": "good-model", "owned_by": "lab", "context_length": 1000,
             "pricing": {"currency_unit": "USD", "prompt": "0.000001", "completion": "0.000002"}},
            {"id": "whisper", "owned_by": "x", "pricing": {}}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((dict(self.headers), body))
        if body["messages"][0]["content"] == "fail":
            return self._json(429, {"error": {"message": "slow down"}})
        if not body.get("stream"):
            return self._json(200, {"choices": [{"message": {"content": "ok"}}],
                                    "usage": {"prompt_tokens": 100, "completion_tokens": 50}})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in ({"choices": [{"delta": {"content": "o"}}], "usage": None},
                      {"choices": [{"delta": {"content": "k"}}], "usage": None},
                      {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 1000}}):
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")


@pytest.fixture
def upstream(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
    SEEN.clear()
    monkeypatch.setattr(api, "INFERENCE_URL", f"http://127.0.0.1:{srv.server_address[1]}/v1")
    monkeypatch.setattr(api, "INFERENCE_KEY", "up-key")
    monkeypatch.setattr(api, "INFERENCE_MODELS", ["good-model", "absent-model"])
    monkeypatch.setattr(api, "_CATALOG", {"at": 0.0, "models": {}})
    yield srv
    srv.shutdown()
    srv.server_close()


def chat(server, content="hello", stream=False, model="good-model", token=None):  # noqa: F811
    return call(server, "POST", "/v1/chat/completions",
                {"model": model, "stream": stream, "messages": [{"role": "user", "content": content}]}, token=token)


def test_closed_without_upstream_key(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "INFERENCE_KEY", "")
    monkeypatch.setattr(api, "INFERENCE_ALLOW_ANON", False)
    assert call(server, "GET", "/v1/models", token="")[0] == 503
    assert chat(server)[0] == 503


def test_models_public_and_filtered(server, upstream):  # noqa: F811
    s, out = call(server, "GET", "/v1/models", token="")
    assert s == 200
    assert [m["id"] for m in out["data"]] == ["good-model"]          # liste blanche ∩ catalogue
    assert out["data"][0]["pricing"]["prompt_per_million"] == 1.0
    assert out["data"][0]["pricing"]["completion_per_million"] == 2.0


def test_chat_needs_hangar_key(server, upstream):  # noqa: F811
    assert chat(server, token="nope")[0] == 401
    assert chat(server, token="")[0] == 401
    assert SEEN == []


def test_chat_relays_and_counts(server, upstream):  # noqa: F811
    s, out = chat(server, SECRET)
    assert s == 200 and out["choices"][0]["message"]["content"] == "ok"
    headers, body = SEEN[0]
    assert headers["Authorization"] == "Bearer up-key"               # notre clé, jamais celle du client
    assert body["messages"][0]["content"] == SECRET
    [u] = api.inference_usage("test")
    assert (u["requests"], u["prompt_tokens"], u["completion_tokens"]) == (1, 100, 50)
    assert u["cost_usd"] == pytest.approx(100e-6 + 100e-6)
    s, me = call(server, "GET", "/me")
    assert me["inference"]["spent_usd"] == pytest.approx(0.0002, abs=1e-4)


def test_stream_relayed_with_usage(server, upstream):  # noqa: F811
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request("POST", "/v1/chat/completions", json.dumps(
        {"model": "good-model", "stream": True, "messages": [{"role": "user", "content": "hi"}]}),
        {"Authorization": f"Bearer {server.key}", "Content-Type": "application/json"})
    r = conn.getresponse()
    text = r.read().decode()
    conn.close()
    assert r.status == 200 and r.getheader("Content-Type") == "text/event-stream"
    assert text.count("data: ") == 4 and text.rstrip().endswith("[DONE]")
    assert SEEN[0][1]["stream_options"] == {"include_usage": True}
    [u] = api.inference_usage("test")
    assert u["completion_tokens"] == 1000


def test_unknown_model_and_bad_body(server, upstream):  # noqa: F811
    assert chat(server, model="absent-model")[0] == 404
    assert call(server, "POST", "/v1/chat/completions", {"model": "good-model", "messages": []})[0] == 400
    assert call(server, "POST", "/v1/chat/completions", {"model": "good-model", "stream": "yes",
                                                         "messages": [{"role": "user", "content": "x"}]})[0] == 400


def test_upstream_rate_limit_passed_on(server, upstream):  # noqa: F811
    s, out = chat(server, "fail")
    assert s == 429 and out["error"]["message"] == "slow down"


def test_budget_blocks_until_next_month(server, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "INFERENCE_BUDGET_PRO_USD", 0.0001)
    assert chat(server)[0] == 200                                     # 0,0002 USD dépensés
    s, out = chat(server)
    assert s == 402 and "budget" in out["error"]["message"]
    assert len(SEEN) == 1


def test_nothing_of_the_content_is_stored(server, upstream, capsys):  # noqa: F811
    chat(server, SECRET)
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request("POST", "/v1/chat/completions", json.dumps(
        {"model": "good-model", "stream": True, "messages": [{"role": "user", "content": SECRET}]}),
        {"Authorization": f"Bearer {server.key}", "Content-Type": "application/json"})
    conn.getresponse().read()
    conn.close()
    chat(server, "fail")
    for path in (api.DB_PATH,):
        with open(path, "rb") as f:
            assert SECRET.encode() not in f.read()
    assert SECRET not in capsys.readouterr().out
