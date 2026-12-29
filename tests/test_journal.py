"""Tests for the trading journal store and AI response handling."""
import base64

import pytest

from fastapi.testclient import TestClient

from journal import ai
from journal.server import create_app
from journal.store import JournalStore

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 20).decode()
A, B = "a" * 32, "b" * 32


@pytest.fixture
def store(tmp_path):
    return JournalStore(tmp_path)


def test_result_sign_follows_status(store):
    store.save(A, {"status": "verlust", "r": 1.5, "at": "2026-12-01T10:00:00Z"})
    store.save(B, {"status": "gewinn", "r": -2, "at": "2026-12-02T10:00:00Z"})
    assert [(e["id"], e["r"]) for e in store.entries()] == [(B, 2), (A, -1.5)]


def test_open_trade_has_no_result(store):
    store.save(A, {"status": "offen", "r": 3})
    assert store.entries()[0]["r"] is None


def test_repeated_save_updates_instead_of_duplicating(store):
    store.save(A, {"setup": "Breakout"})
    store.save(A, {"setup": "Retest"})
    assert [e["setup"] for e in store.entries()] == ["Retest"]


def test_screenshots_are_removed_with_their_entry(store):
    first, second = store.add_shot(A, PNG), store.add_shot(B, PNG)
    store.save(A, {"shots": [first, second]})
    store.save(A, {"shots": [second]})
    assert [p.name for p in store.shots_dir.iterdir()] == [second]
    store.delete(A)
    assert not list(store.shots_dir.iterdir()) and store.entries() == []


def test_rejects_bad_ids_and_files(store):
    with pytest.raises(ValueError):
        store.save("../x", {})
    with pytest.raises(ValueError):
        store.add_shot(A, base64.b64encode(b"<svg onload=alert(1)>").decode())
    with pytest.raises(ValueError):
        store.shot_path("../../.env")


def test_evaluate_reads_fenced_json(monkeypatch):
    monkeypatch.setattr(ai, "_ask", lambda *_: '```json\n{"setup": "Breakout", "mood": null}\n```')
    assert ai.evaluate("", [], []) == {"setup": "Breakout", "mood": ""}


def test_http_round_trip(store):
    client = TestClient(create_app(store))
    name = client.put(f"/api/shots/{A}", json={"b64": PNG}).json()["name"]
    saved = client.put(f"/api/entries/{A}", json={"setup": "Breakout", "shots": [name]}).json()
    assert saved["entries"][0]["shots"] == [name]
    assert client.get(f"/shots/{name}").headers["content-type"] == "image/png"
    assert client.put("/api/entries/nope", json={}).status_code == 400
    assert client.delete(f"/api/entries/{A}").json()["entries"] == []
    assert client.get(f"/shots/{name}").status_code == 404
