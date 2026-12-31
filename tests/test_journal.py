"""Storage and HTTP interface."""
import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg_pool
import pytest
from fastapi.testclient import TestClient

from journal.login import Login
from journal.server import create_app, database_url, online_app
from journal.store import Conflict, LocalStore, PostgresStore

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
A, B, C = "a" * 32, "b" * 32, "c" * 32


DATABASE = os.environ.get("TEST_DATABASE_URL")


def empty_postgres():
    if not DATABASE:
        pytest.skip("TEST_DATABASE_URL is not set")
    import psycopg

    with psycopg.connect(DATABASE) as con:
        con.execute("DROP TABLE IF EXISTS entries, shots, failed_logins, login")
    return PostgresStore(DATABASE)


@pytest.fixture(params=["local", "postgres"])
def store(request, tmp_path):
    if request.param == "local":
        yield LocalStore(tmp_path)
    else:
        found = empty_postgres()
        yield found
        found._pool.close()


@pytest.fixture
def local(tmp_path):
    return LocalStore(tmp_path)


@pytest.fixture
def client(store):
    return TestClient(create_app(store), base_url="http://localhost", headers={"X-Journal": "1"})


def test_every_field_survives_a_restart(store):
    store.add_shot(A, PNG)
    entry = {
        "note": "Früh rein, „nervös“ 😬\nzweite Zeile ? %s", "setup": "Breakout", "market": "EUR/USD", "tf": "M15", "dir": "short", "mood": "FOMO",
        "entry": 1.085, "stop": 1.087, "target": 1.08, "exit": 1.081, "status": "gewinn", "r": 2, "pnl": 120.55, "plan": "teils",
        "mistakes": ["Zu früh rein", "Eigener"], "lesson": "Warten", "at": "2026-12-01T10:00:00+00:00", "shots": [f"{A}.png"],
        "ai": {"chart": "x", "zustand": "y", "hinweis": "z"},
    }
    store.save(A, entry)
    again = LocalStore(store.db_path.parent) if isinstance(store, LocalStore) else PostgresStore(DATABASE)
    assert again.entries() == [{**entry, "id": A, "rev": 1}] and again.read_shot(f"{A}.png") == PNG


def test_result_sign_follows_status(store):
    store.save(A, {"status": "verlust", "r": 1.5, "at": "2026-12-01T10:00:00Z"})
    store.save(B, {"status": "offen", "r": 3, "at": "2026-12-02T10:00:00Z"})
    assert [e["r"] for e in store.entries()] == [None, -1.5]


def test_order_follows_time_then_entry(store):
    store.save(A, {"setup": "1", "at": "2026-12-01T12:00:00+02:00"})
    store.save(B, {"setup": "3", "at": "2026-12-01T11:00:00.5Z"})
    store.save(C, {"setup": "2", "at": "2026-12-01T10:00:00Z"})
    store.save("0" * 32, {"setup": "2b", "at": "2026-12-01T10:00:00Z"})
    assert [e["setup"] for e in store.entries()] == ["3", "2b", "2", "1"]


def test_second_window_cannot_overwrite(store):
    store.save(A, {"setup": "eins"})
    store.save(A, {"setup": "zwei"}, rev=1)
    with pytest.raises(Conflict):
        store.save(A, {"setup": "alt"}, rev=1)
    store.delete(A)
    with pytest.raises(Conflict):
        store.save(A, {"setup": "alt"}, rev=2)


def test_parallel_edits_let_exactly_one_win(store):
    store.save(A, {"setup": "start"})

    def edit(number):
        try:
            store.save(A, {"setup": str(number)}, rev=1)
            return number
        except Conflict:
            return None

    with ThreadPoolExecutor(8) as pool:
        winners = [n for n in pool.map(edit, range(8)) if n is not None]
    assert len(winners) == 1 and store.entries()[0]["setup"] == str(winners[0])


def test_replaced_screenshot_is_removed_and_shared_one_kept(store):
    first, second = store.add_shot(A, PNG), store.add_shot(B, PNG)
    store.save(A, {"shots": [first, second]})
    store.save(B, {"shots": [second]})
    store.save(A, {"setup": "x"})
    assert not store.has_shot(first) and store.has_shot(second)


def test_deleted_trade_comes_back_with_its_screenshot(store):
    name = store.add_shot(A, PNG)
    store.save(A, {"setup": "x", "shots": [name]})
    store.delete(A)
    store.delete_shot(name)
    assert store.entries() == [] and store.has_shot(name)
    store.undelete(A)
    assert store.entries()[0]["shots"] == [name]


def age(store, name):
    """Make a screenshot look 40 days old."""
    if isinstance(store, LocalStore):
        os.utime(store.shots_dir / name, (time.time() - 40 * 86400,) * 2)
    else:
        with store._db(write=True) as run:
            run("UPDATE shots SET added_at = now() - interval '40 days' WHERE name = ?", name)


def test_upkeep_removes_only_what_is_old_and_unused(store):
    trashed, used, fresh = (store.add_shot(i, PNG) for i in (A, B, C))
    store.save(A, {"shots": [trashed]})
    store.save(B, {"shots": [used]})
    store.delete(A)
    with store._db(write=True) as run:
        run("UPDATE entries SET deleted_at = '2020-01-01' WHERE id = ?", A)
    age(store, trashed)
    age(store, used)
    store.maintain()
    assert [store.has_shot(name) for name in (trashed, used, fresh)] == [False, True, True]
    with store._db() as run:
        assert run("SELECT id FROM entries") == [(B,)]


def test_daily_copy_keeps_the_newest_14(local):
    local.save(A, {"setup": "x"})
    for day in range(10, 30):
        (local.backups_dir / f"journal-2020-01-{day}.db").touch()
    local.maintain()
    copies = sorted(local.backups_dir.iterdir())
    assert len(copies) == 14
    with sqlite3.connect(copies[-1]) as con:
        assert con.execute("SELECT id FROM entries").fetchall() == [(A,)]


def test_opens_a_journal_of_the_first_version(tmp_path):
    with sqlite3.connect(tmp_path / "journal.db") as con:
        con.execute("CREATE TABLE entries (id TEXT PRIMARY KEY, at TEXT NOT NULL, body TEXT NOT NULL)")
        body = {"note": "alt", "setup": "Range", "status": "gewinn", "r": 2, "at": "2026-12-01T10:00:00+00:00", "shots": [], "ai": None}
        con.execute("INSERT INTO entries VALUES (?, ?, ?)", (A, body["at"], json.dumps(body)))
    LocalStore(tmp_path)
    entry = LocalStore(tmp_path).entries()[0]
    assert (entry["setup"], entry["r"], entry["rev"], entry["mistakes"], entry["exit"]) == ("Range", 2, 1, [], None)


def test_restore_adds_but_never_overwrites(store):
    assert store.restore(A, {"setup": "aus Backup"})
    store.save(A, {"setup": "geändert"})
    assert not store.restore(A, {"setup": "aus Backup"})
    assert store.entries()[0]["setup"] == "geändert"
    store.delete(A)
    assert store.restore(A, {"setup": "aus Backup"}) and store.entries()[0]["setup"] == "aus Backup"


def test_rejects_bad_ids_and_files(store):
    for attempt in (
        lambda: store.save("../x", {}),
        lambda: store.add_shot(A, b"<svg onload=alert(1)>"),
        lambda: store.add_shot("../x", PNG),
        lambda: store.read_shot("../../.env"),
        lambda: store.save(A, {"shots": [f"{B}.png"]}),
    ):
        with pytest.raises(ValueError):
            attempt()
    assert store.entries() == []


def test_http_round_trip(client):
    name = client.put(f"/api/shots/{A}", content=PNG).json()["name"]
    saved = client.put(f"/api/entries/{A}", json={"setup": "Breakout", "shots": [name], "status": "gewinn", "r": 2}).json()
    assert saved["entries"][0]["shots"] == [name] and saved["login"] is False
    shot = client.get(f"/shots/{name}")
    assert shot.content == PNG and shot.headers["content-type"] == "image/png"
    assert client.get("/api/report").json()["summary"]["sum"] == 2
    assert client.get("/api/report", params={"since": "2999-01-01T00:00:00.000Z"}).json()["summary"]["closed"] == 0
    assert client.put(f"/api/entries/{A}", json={"setup": "x", "rev": 9}).status_code == 409
    assert client.put("/api/entries/nope", json={}).status_code == 400
    assert client.get(f"/shots/{C}.png").status_code == 404
    assert client.delete(f"/api/entries/{A}").json()["entries"] == []
    assert len(client.post(f"/api/entries/{A}/undelete").json()["entries"]) == 1
    assert client.post(f"/api/entries/{A}/restore", json={}).json() == {"added": False}
    for path in ("/", "/web/app.js", "/web/zip.js", "/web/style.css", "/web/geist.woff2"):
        assert client.get(path).status_code == 200


def test_other_websites_are_kept_out(local):
    client = TestClient(create_app(local), base_url="http://localhost")
    assert client.put(f"/api/entries/{A}", json={}).status_code == 403
    assert client.get("/api/state", headers={"Host": "evil.example"}).status_code == 400


def test_csv_opens_in_german_excel(client):
    client.put(f"/api/entries/{A}", json={"setup": "=1+1", "status": "verlust", "r": 1.5, "note": "a;b\nc", "mistakes": ["x", "y"]})
    text = client.get("/api/export.csv").content.decode("utf-8-sig")
    assert "'=1+1" in text and ";-1,5;" in text and '"a;b\nc"' in text and "x, y" in text


def test_prompts_for_a_chat(client):
    client.put(f"/api/entries/{A}", json={"setup": "Range", "status": "gewinn", "r": 1})
    assert "Range" in client.post("/api/evaluate/prompt", json={"note": "müde", "shots": []}).json()["text"]
    assert "100%" in client.post("/api/review/prompt", json={"unit": "r"}).json()["text"]


# ── Online version ───────────────────────────────────────────────────────────


@pytest.fixture
def website(monkeypatch):
    empty_postgres()
    monkeypatch.setenv("DATABASE_URL", DATABASE or "")
    monkeypatch.setenv("JOURNAL_PASSWORD", "geheim-genug")
    return TestClient(online_app(), base_url="https://journal.example", headers={"X-Journal": "1"}, follow_redirects=False)


def test_nothing_is_readable_or_writable_without_the_password(website):
    routes = [(method, route.path) for route in website.app.routes if getattr(route, "methods", None) for method in route.methods]
    assert len(routes) > 15
    for method, path in routes:
        if path == "/login":
            continue
        answer = website.request(method, path.format(entry_id=A, shot_id=A, name=f"{A}.png"), content=b"{}")
        assert answer.status_code in (303, 401), (method, path)
        assert answer.headers.get("location", "/login") == "/login"


def test_login_and_logout(website):
    assert website.post("/login", content="password=falsch").status_code == 401
    answer = website.post("/login", content="password=geheim-genug")
    cookie = answer.headers["set-cookie"]
    assert answer.status_code == 303 and all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=lax"))
    assert website.get("/").status_code == 200 and website.get("/api/state").json()["login"] is True
    assert website.put(f"/api/entries/{A}", json={}, headers={"X-Journal": ""}).status_code == 403
    website.post("/api/logout")
    assert website.get("/api/state").status_code == 401


def test_first_visitor_chooses_the_password(website, monkeypatch):
    monkeypatch.delenv("JOURNAL_PASSWORD")

    def visitor():
        return TestClient(online_app(), base_url="https://journal.example", headers={"X-Journal": "1"}, follow_redirects=False)

    first, other = visitor(), visitor()
    assert first.get("/").headers["location"] == "/login" and first.get("/api/state").status_code == 401
    assert "Leg dein Passwort fest" in first.get("/login").text
    assert "zu kurz" in first.post("/login", content="password=kurz&repeat=kurz").text
    assert "verschieden" in first.post("/login", content="password=mein-passwort&repeat=mein-passwrot").text
    assert "Leg dein Passwort fest" in other.get("/login").text
    assert first.post("/login", content="password=mein-passwort&repeat=mein-passwort").status_code == 303
    assert first.get("/api/state").status_code == 200
    # Nobody can choose again, also on a server that started earlier or later.
    for late in (other, visitor()):
        assert late.post("/login", content="password=uebernahme&repeat=uebernahme").status_code == 401
        assert "Leg dein Passwort fest" not in late.get("/login").text
        assert late.post("/login", content="password=mein-passwort").status_code == 303
        assert late.get("/api/state").status_code == 200
    # A forgotten password is replaced in the Vercel settings.
    monkeypatch.setenv("JOURNAL_PASSWORD", "ganz-neues")
    reset = visitor()
    assert reset.post("/login", content="password=mein-passwort").status_code == 401
    assert reset.post("/login", content="password=ganz-neues").status_code == 303


def test_forged_and_expired_cookies(monkeypatch):
    login = Login.from_password("geheim-genug")
    good = login.cookie()
    assert login.valid(good) and not Login.from_password("anderes-passwort").valid(good)
    expires, signature = good.split(".")
    for bad in (None, "", ".", "x", f"{int(expires) + 1}.{signature}", f"{expires}.", f"{expires}.ä", f"²{expires}.{signature}"):
        assert not login.valid(bad)
    monkeypatch.setattr(time, "time", lambda: int(expires) + 1)
    assert not login.valid(good)


def test_guessing_is_stopped(website):
    for _ in range(10):
        assert website.post("/login", content="password=x", headers={"X-Real-Ip": "1.2.3.4"}).status_code == 401
    assert website.post("/login", content="password=geheim-genug", headers={"X-Real-Ip": "1.2.3.4"}).status_code == 429
    assert website.post("/login", content="password=geheim-genug", headers={"X-Real-Ip": "5.6.7.8"}).status_code == 303


def test_unfinished_setup_says_what_is_missing(monkeypatch):
    for key in [key for key, value in os.environ.items() if value.startswith("postgres")] + ["JOURNAL_PASSWORD"]:
        monkeypatch.delenv(key, raising=False)
    page = TestClient(online_app()).get("/")
    assert page.status_code == 503 and "Neon" in page.text
    monkeypatch.setenv("STORAGE_DATABASE_URL_UNPOOLED", "postgresql://direct/x")
    monkeypatch.setenv("STORAGE_DATABASE_URL", "postgresql://pooled/x")
    assert database_url() == "postgresql://pooled/x"


def test_database_outage_is_explained(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:9/x")
    monkeypatch.setenv("JOURNAL_PASSWORD", "geheim-genug")
    monkeypatch.setattr("psycopg_pool.ConnectionPool.connection", lambda *_: (_ for _ in ()).throw(psycopg_pool.PoolTimeout()))
    answer = TestClient(online_app(), base_url="https://journal.example").post("/login", content="password=geheim-genug")
    assert answer.status_code == 503 and "Datenbank antwortet nicht" in answer.text
    monkeypatch.delenv("JOURNAL_PASSWORD")
    visitor = TestClient(online_app(), base_url="https://journal.example")
    assert visitor.get("/").status_code == 503 and visitor.get("/api/state").json()["detail"].startswith("Die Datenbank")
