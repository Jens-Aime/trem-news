"""Storage and HTTP interface."""
import base64
import io
import json
import os
import sqlite3
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from journal.server import create_app
from journal.store import Conflict, JournalStore

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"0" * 20
PNG = base64.b64encode(PNG_BYTES).decode()
A, B, C = "a" * 32, "b" * 32, "c" * 32


@pytest.fixture
def store(tmp_path):
    return JournalStore(tmp_path)


@pytest.fixture
def client(store):
    return TestClient(create_app(store), base_url="http://localhost", headers={"X-Journal": "1"})


def shots(store):
    return sorted(p.name for p in store.shots_dir.iterdir())


def test_every_field_survives_a_restart(store, tmp_path):
    store.add_shot(A, PNG)
    entry = {
        "note": "Früh rein, „nervös“ 😬\nzweite Zeile", "setup": "Breakout", "market": "EUR/USD", "tf": "M15", "dir": "short", "mood": "FOMO",
        "entry": 1.085, "stop": 1.087, "target": 1.08, "exit": 1.081, "status": "gewinn", "r": 2, "pnl": 120.55, "plan": "teils",
        "mistakes": ["Zu früh rein", "Eigener"], "lesson": "Warten", "at": "2026-12-01T10:00:00+00:00", "shots": [f"{A}.png"],
        "ai": {"chart": "x", "zustand": "y", "hinweis": "z"},
    }
    store.save(A, entry)
    assert JournalStore(tmp_path).entries() == [{**entry, "id": A, "rev": 1}]


def test_result_sign_follows_status(store):
    store.save(A, {"status": "verlust", "r": 1.5, "at": "2026-12-01T10:00:00Z"})
    store.save(B, {"status": "offen", "r": 3, "at": "2026-12-02T10:00:00Z"})
    assert [e["r"] for e in store.entries()] == [None, -1.5]


def test_order_follows_time_not_time_zone_text(store):
    store.save(A, {"setup": "früher", "at": "2026-12-01T12:00:00+02:00"})
    store.save(B, {"setup": "später", "at": "2026-12-01T11:00:00Z"})
    assert [e["setup"] for e in store.entries()] == ["später", "früher"]


def test_second_window_cannot_overwrite(store):
    store.save(A, {"setup": "eins"})
    store.save(A, {"setup": "zwei"}, rev=1)
    with pytest.raises(Conflict):
        store.save(A, {"setup": "alt"}, rev=1)
    store.delete(A)
    with pytest.raises(Conflict):
        store.save(A, {"setup": "alt"}, rev=2)


def test_replaced_screenshot_is_removed_and_shared_one_kept(store):
    first, second = store.add_shot(A, PNG), store.add_shot(B, PNG)
    store.save(A, {"shots": [first, second]})
    store.save(B, {"shots": [second]})
    store.save(A, {"setup": "x"})
    assert shots(store) == [second]


def test_deleted_trade_comes_back_with_its_screenshot(store):
    name = store.add_shot(A, PNG)
    store.save(A, {"setup": "x", "shots": [name]})
    store.delete(A)
    store.delete_shot(name)
    assert store.entries() == [] and shots(store) == [name]
    store.undelete(A)
    assert store.entries()[0]["shots"] == [name]


def test_upkeep_empties_old_trash_only(store):
    old, new = store.add_shot(A, PNG), store.add_shot(B, PNG)
    store.save(A, {"shots": [old]})
    store.save(B, {"shots": [new]})
    store.delete(A)
    store.delete(B)
    with sqlite3.connect(store.db_path) as con:
        con.execute("UPDATE entries SET deleted_at = '2020-01-01' WHERE id = ?", (A,))
    long_ago = time.time() - 40 * 86400
    os.utime(store.shot_path(old), (long_ago, long_ago))
    os.utime(store.shot_path(new), (long_ago, long_ago))
    for day in range(10, 30):
        (store.backups_dir / f"journal-2020-01-{day}.db").touch()
    store.maintain()
    assert shots(store) == [new]
    backups = sorted(store.backups_dir.iterdir())
    assert len(backups) == 14
    with sqlite3.connect(backups[-1]) as con:
        assert con.execute("SELECT id FROM entries").fetchall() == [(B,)]


def test_opens_a_journal_of_the_first_version(tmp_path):
    with sqlite3.connect(tmp_path / "journal.db") as con:
        con.execute("CREATE TABLE entries (id TEXT PRIMARY KEY, at TEXT NOT NULL, body TEXT NOT NULL)")
        body = {"note": "alt", "setup": "Range", "status": "gewinn", "r": 2, "at": "2026-12-01T10:00:00+00:00", "shots": [], "ai": None}
        con.execute("INSERT INTO entries VALUES (?, ?, ?)", (A, body["at"], json.dumps(body)))
    JournalStore(tmp_path)
    entry = JournalStore(tmp_path).entries()[0]
    assert (entry["setup"], entry["r"], entry["rev"], entry["mistakes"], entry["exit"]) == ("Range", 2, 1, [], None)


def test_backup_restores_into_an_empty_journal(store, tmp_path):
    name = store.add_shot(A, PNG)
    store.save(A, {"setup": "Breakout", "status": "gewinn", "r": 2, "shots": [name], "at": "2026-12-01T10:00:00Z"})
    store.save(B, {"setup": "Range", "at": "2026-12-02T10:00:00Z"})
    backup, other = store.export_zip(), JournalStore(tmp_path / "neu")
    assert other.import_zip(backup) == {"added": 2, "skipped": 0}
    assert other.entries() == store.entries() and other.shot_path(name).read_bytes() == PNG_BYTES
    other.save(A, {"setup": "geändert"})
    assert other.import_zip(backup) == {"added": 0, "skipped": 2}
    assert {e["setup"] for e in other.entries()} == {"geändert", "Range"}


def test_broken_or_hostile_backups_are_harmless(store):
    def pack(**files):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in files.items():
                archive.writestr(name.replace("__", "/"), data)
        return buffer.getvalue()

    for bad in (b"", b"PK kaputt", pack(x="1"), pack(**{"entries.json": "{"}), pack(**{"entries.json": '{"a":1}'}), pack(**{"entries.json": "[1]"})):
        with pytest.raises(ValueError):
            store.import_zip(bad)
    evil = [{"id": "../../x", "setup": "a"}, {"id": A, "setup": "b", "shots": [f"{B}.png", "../../../etc/passwd"]}]
    assert store.import_zip(pack(**{"entries.json": json.dumps(evil), f"shots/{B}.png": "<script>"})) == {"added": 1, "skipped": 1}
    assert store.entries()[0]["shots"] == [] and shots(store) == []


def test_rejects_bad_ids_and_files(store):
    with pytest.raises(ValueError):
        store.save("../x", {})
    with pytest.raises(ValueError):
        store.add_shot(A, base64.b64encode(b"<svg onload=alert(1)>").decode())
    with pytest.raises(ValueError):
        store.shot_path("../../.env")
    with pytest.raises(ValueError):
        store.save(A, {"shots": [f"{B}.png"]})
    assert store.entries() == []


def test_http_round_trip(client):
    name = client.put(f"/api/shots/{A}", json={"b64": PNG}).json()["name"]
    saved = client.put(f"/api/entries/{A}", json={"setup": "Breakout", "shots": [name], "status": "gewinn", "r": 2}).json()
    assert saved["entries"][0]["shots"] == [name]
    assert client.get(f"/shots/{name}").content == PNG_BYTES
    assert client.get("/api/report").json()["summary"]["sum"] == 2
    assert client.get("/api/report", params={"since": "2999-01-01T00:00:00.000Z"}).json()["summary"]["closed"] == 0
    assert client.put(f"/api/entries/{A}", json={"setup": "x", "rev": 9}).status_code == 409
    assert client.put("/api/entries/nope", json={}).status_code == 400
    assert client.get(f"/shots/{C}.png").status_code == 404
    assert client.delete(f"/api/entries/{A}").json()["entries"] == []
    assert len(client.post(f"/api/entries/{A}/undelete").json()["entries"]) == 1
    backup = client.get("/api/backup.zip").content
    assert client.post("/api/restore", content=backup).json()["skipped"] == 1
    assert client.post("/api/restore", content=b"x").status_code == 400
    for path in ("/", "/web/app.js", "/web/style.css", "/web/geist.woff2"):
        assert client.get(path).status_code == 200


def test_other_websites_are_kept_out(client):
    assert client.put(f"/api/entries/{A}", json={}, headers={"X-Journal": ""}).status_code == 403
    assert client.get("/api/state", headers={"Host": "evil.example"}).status_code == 400


def test_csv_opens_in_german_excel(client):
    client.put(f"/api/entries/{A}", json={"setup": "=1+1", "status": "verlust", "r": 1.5, "note": "a;b\nc", "mistakes": ["x", "y"]})
    text = client.get("/api/export.csv").content.decode("utf-8-sig")
    assert "'=1+1" in text and ";-1,5;" in text and '"a;b\nc"' in text and "x, y" in text


def test_prompts_for_a_chat(client):
    client.put(f"/api/entries/{A}", json={"setup": "Range", "status": "gewinn", "r": 1})
    assert "Range" in client.post("/api/evaluate/prompt", json={"note": "müde", "shots": []}).json()["text"]
    assert "100%" in client.post("/api/review/prompt", json={"unit": "r"}).json()["text"]
