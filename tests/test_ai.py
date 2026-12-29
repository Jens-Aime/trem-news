"""AI calls through the real SDK against a local stand-in for the Claude API."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from journal import ai, stats
from journal.store import clean

ANSWER = {
    "setup": "Breakout Retest", "market": "EUR/USD", "tf": "M15", "dir": "long", "mood": "FOMO", "entry": 1.085,
    "stop": 1.083, "target": None, "chart": "Ausbruch über den Widerstand.", "zustand": "Ungeduldig.", "hinweis": "Warte den Retest ab.",
}


@pytest.fixture
def claude(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        requests, status, text, stop = [], 200, json.dumps(ANSWER), "end_turn"

        def do_POST(self):
            Handler.requests.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            body = {
                "id": "msg_1", "type": "message", "role": "assistant", "model": "m", "stop_reason": Handler.stop, "stop_sequence": None,
                "content": [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": Handler.text}],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            } if Handler.status == 200 else {"type": "error", "error": {"type": "x", "message": "kaputt"}}
            data = json.dumps(body).encode()
            self.send_response(Handler.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    yield Handler
    server.shutdown()
    server.server_close()


def test_evaluation_request_and_result(claude):
    result = ai.evaluate("Bin zu spät dran", ["Breakout Retest"], [("a" * 32 + ".png", b"img")])
    assert result["setup"] == "Breakout Retest" and result["mood"] == "FOMO" and result["entry"] == 1.085 and result["target"] is None
    assert result["ai"]["hinweis"] == ANSWER["hinweis"]
    path, headers, body = claude.requests[0]
    assert path == "/v1/messages" and "test-key" in str(headers) and body["model"] == "claude-opus-5-6"
    image, prompt = body["messages"][0]["content"]
    assert image["source"] == {"type": "base64", "media_type": "image/png", "data": "aW1n"}
    assert "Bin zu spät dran" in prompt["text"] and "Breakout Retest" in prompt["text"]
    schema = body["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"]) == set(ANSWER)


@pytest.mark.parametrize("status,words", [(401, "ungültig"), (429, "Limit"), (400, "kaputt"), (529, "kaputt")])
def test_api_errors_become_readable(claude, status, words):
    claude.status = status
    with pytest.raises(ai.AIError, match=words):
        ai.evaluate("x", [], [])


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_incomplete_answers_are_not_used(claude, stop):
    claude.stop = stop
    with pytest.raises(ai.AIError):
        ai.evaluate("x", [], [])


def test_unreachable_api(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with pytest.raises(ai.AIError, match="erreichbar"):
        ai.evaluate("x", [], [])


def test_pasted_answer_is_checked():
    pasted = 'Gerne!\n```json\n{"setup": "Range", "mood": "happy", "dir": "up", "entry": "1.2", "chart": "x"}\n```'
    result = ai.parse_evaluation(pasted)
    assert (result["setup"], result["mood"], result["dir"], result["entry"]) == ("Range", "", "", None)
    for bad in ("", "kein json", "{kaputt}", '{"a": 1}', "[1]"):
        with pytest.raises(ai.AIError):
            ai.parse_evaluation(bad)


def test_review_gets_finished_figures(claude):
    claude.text = "Läuft."
    entries = [{**clean({"status": "gewinn", "r": 2, "mood": "ruhig", "note": "nach Plan"}), "id": "1"}, {**clean({"status": "verlust", "r": 1, "mood": "FOMO"}), "id": "2"}]
    assert ai.review(stats.report(entries), entries) == "Läuft."
    prompt = claude.requests[0][2]["messages"][0]["content"][0]["text"]
    figures = json.loads(prompt.split("<kennzahlen>")[1].split("</kennzahlen>")[0])
    assert figures["gesamt"]["trefferquote"] == "50%" and figures["gesamt"]["summe"] == 1
    assert {row["name"]: row["summe"] for row in figures["nach Stimmung"]} == {"ruhig": 2, "FOMO": -1}
    assert "nach Plan" in prompt
