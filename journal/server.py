"""Web server for the trading journal.

On this computer: python -m journal.server
Online: app.py in the project root serves online_app()
"""
from __future__ import annotations

import csv
import html
import io
import logging
import os
import socket
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import uvicorn
from dotenv import load_dotenv
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from journal import ai, stats
from journal.login import COOKIE, MAX_AGE, MAX_FAILURES, MIN_LENGTH, Login
from journal.store import MAX_IMAGE_BYTES, MISTAKES, MOODS, Conflict, JournalStore, LocalStore, PostgresStore, StoreDown

ROOT = Path(__file__).resolve().parents[1]
WEB = Path(__file__).with_name("web")
_MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif"}

logger = logging.getLogger(__name__)

_CSV = [
    ("Zeitpunkt", "at"), ("Setup", "setup"), ("Markt", "market"), ("Zeitrahmen", "tf"), ("Richtung", "dir"),
    ("Einstieg", "entry"), ("Stop", "stop"), ("Ziel", "target"), ("Ausstieg", "exit"), ("Ergebnis", "status"),
    ("R", "r"), ("Betrag", "pnl"), ("Stimmung", "mood"), ("Plan eingehalten", "plan"), ("Fehler", "mistakes"),
    ("Gedanken", "note"), ("Gelernt", "lesson"),
]


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return repr(value).replace(".", ",")
    text = ", ".join(value) if isinstance(value, list) else str(value)
    # Excel would run text that starts like a formula.
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _small_page(content: str, status: int = 200) -> HTMLResponse:
    page = (WEB / "login.html").read_text(encoding="utf-8").replace("<!-- content -->", content)
    return HTMLResponse(page, status_code=status, headers={"Cache-Control": "no-store"})


def _login_page(error: str = "", status: int = 200) -> HTMLResponse:
    return _small_page(
        '<form method="post" action="/login"><label for="password">Passwort</label>'
        '<input class="field" id="password" name="password" type="password" autocomplete="current-password" required autofocus>'
        f'<p class="err" role="alert">{html.escape(error)}</p><button class="btn main">Anmelden</button></form>',
        status,
    )


def _first_password_page(error: str = "", status: int = 200) -> HTMLResponse:
    field = '<input class="field" id="{0}" name="{0}" type="password" autocomplete="new-password" minlength="%d" required{1}>' % MIN_LENGTH
    return _small_page(
        '<h2>Leg dein Passwort fest</h2><p class="hint">Damit öffnest du das Journal auf jedem Gerät. Es hat mindestens 8 Zeichen.</p>'
        f'<form method="post" action="/login"><label for="password">Neues Passwort</label>{field.format("password", " autofocus")}'
        f'<label for="repeat">Noch einmal</label>{field.format("repeat", "")}'
        f'<p class="err" role="alert">{html.escape(error)}</p><button class="btn main">Speichern und öffnen</button></form>',
        status,
    )


_DOWN = "Die Datenbank antwortet nicht. Versuch es gleich noch einmal."


def create_app(store: JournalStore, online: bool = False, password: str = "") -> FastAPI:
    """Online the journal is a public website behind a login, otherwise it only serves this computer.

    Without a fixed password the first visitor chooses it, and the store keeps it.
    """
    app = FastAPI(title="Trading Journal", docs_url=None, redoc_url=None, openapi_url=None)
    fixed = Login.from_password(password) if password else None
    known: list[Login] = []

    def current_login() -> Login | None:
        if fixed or known:
            return fixed or known[0]
        secret = store.login_secret()
        if secret is None:
            return None
        known[:] = [Login(secret)]
        return known[0]

    if not online:
        # Only this computer and the person's own Codespace may talk to the journal.
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "*.app.github.dev"])

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if online and path != "/login" and not path.startswith("/web/"):
            try:
                login = await run_in_threadpool(current_login)
            except StoreDown as exc:
                return await store_down(request, exc)
            if login is None or not login.valid(request.cookies.get(COOKIE)):
                return RedirectResponse("/login", 303) if path == "/" else JSONResponse({"detail": "Melde dich neu an."}, status_code=401)
        # Other websites cannot send this header, so they cannot change the journal.
        if request.method not in ("GET", "HEAD") and path != "/login" and request.headers.get("x-journal") != "1":
            return JSONResponse({"detail": "missing X-Journal header"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Robots-Tag"] = "noindex"
        if path.startswith("/web/"):
            response.headers["Cache-Control"] = "no-cache"
        elif not path.startswith("/shots/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.add_middleware(GZipMiddleware, minimum_size=2000, compresslevel=5)

    @app.exception_handler(StoreDown)
    async def store_down(request: Request, exc: StoreDown) -> Response:
        logger.error("database unavailable: %s", exc)
        if request.url.path in ("/", "/login"):
            return _small_page(f'<p class="err" role="alert">{_DOWN}</p>', 503)
        return JSONResponse({"detail": _DOWN}, status_code=503)

    if online:

        @app.get("/login")
        def login_page() -> Response:
            return _login_page() if current_login() else _first_password_page()

        @app.post("/login")
        async def log_in(request: Request) -> Response:
            fields = parse_qs((await request.body())[:4000].decode("utf-8", "replace"))
            entered, repeat = (fields.get(name, [""])[0] for name in ("password", "repeat"))
            # Vercel sets this header itself, so a visitor cannot fake it.
            ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "")
            return await run_in_threadpool(check_password, entered, repeat, ip)

        def check_password(entered: str, repeat: str, ip: str) -> Response:
            login = current_login()
            if login is None:
                if len(entered) < MIN_LENGTH:
                    return _first_password_page("Das Passwort ist zu kurz.", 400)
                if entered != repeat:
                    return _first_password_page("Die beiden Passwörter sind verschieden.", 400)
                store.set_login_secret(Login.new_secret(entered))
                login = current_login()  # someone else may have been faster
            if store.failed_logins(ip) >= MAX_FAILURES:
                return _login_page("Zu viele Versuche. Warte 15 Minuten.", 429)
            if not login.matches(entered):
                store.add_failed_login(ip)
                return _login_page("Das Passwort stimmt nicht.", 401)
            response = RedirectResponse("/", 303)
            response.set_cookie(COOKIE, login.cookie(), max_age=MAX_AGE, httponly=True, secure=True, samesite="lax")
            return response

        @app.post("/api/logout")
        def log_out() -> Response:
            response = JSONResponse({"ok": True})
            response.delete_cookie(COOKIE, httponly=True, secure=True, samesite="lax")
            return response

    @app.exception_handler(ValueError)
    async def invalid(_request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(Conflict)
    async def conflict(_request, _exc: Conflict):
        return JSONResponse({"detail": "conflict"}, status_code=409)

    @app.exception_handler(ai.AIError)
    async def ai_failed(_request, exc: ai.AIError):
        logger.warning("AI request failed: %s", exc)
        return JSONResponse({"detail": str(exc)}, status_code=502)

    def state() -> dict[str, Any]:
        return {"entries": store.entries(), "ai": ai.available(), "moods": MOODS, "mistakes": MISTAKES, "login": online}

    def entries_since(since: str) -> list[dict[str, Any]]:
        if not since:
            return store.entries()
        start = datetime.fromisoformat(since.replace("Z", "+00:00"))
        start = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
        return [e for e in store.entries() if datetime.fromisoformat(e["at"]) >= start]

    def known_setups() -> list[str]:
        return list(dict.fromkeys(e["setup"] for e in store.entries() if e["setup"]))

    @app.get("/")
    def page() -> FileResponse:
        return FileResponse(WEB / "index.html")

    @app.get("/api/state")
    def read_state() -> dict[str, Any]:
        return state()

    @app.get("/api/report")
    def read_report(unit: str = "r", tz: str = "UTC", since: str = "") -> dict[str, Any]:
        return stats.report(entries_since(since), unit, tz)

    @app.put("/api/entries/{entry_id}")
    def save(entry_id: str, body: dict[str, Any] = Body()) -> dict[str, Any]:
        rev = body.get("rev")
        store.save(entry_id, body, rev if isinstance(rev, int) else None)
        return state()

    @app.delete("/api/entries/{entry_id}")
    def delete(entry_id: str) -> dict[str, Any]:
        store.delete(entry_id)
        return state()

    @app.post("/api/entries/{entry_id}/undelete")
    def undelete(entry_id: str) -> dict[str, Any]:
        store.undelete(entry_id)
        return state()

    @app.post("/api/entries/{entry_id}/restore")
    def restore(entry_id: str, body: dict[str, Any] = Body()) -> dict[str, bool]:
        return {"added": store.restore(entry_id, body)}

    @app.put("/api/shots/{shot_id}")
    async def upload(shot_id: str, request: Request) -> dict[str, str]:
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_IMAGE_BYTES:
                raise HTTPException(413, "Das Bild ist größer als 20 MB.")
        return {"name": await run_in_threadpool(store.add_shot, shot_id, bytes(data))}

    @app.get("/shots/{name}")
    def shot(name: str) -> Response:
        data = store.read_shot(name)
        if data is None:
            raise HTTPException(404)
        return Response(data, media_type=_MIME[name.rsplit(".", 1)[1]], headers={"Cache-Control": "private, max-age=31536000, immutable"})

    @app.delete("/api/shots/{name}")
    def drop_shot(name: str) -> dict[str, bool]:
        store.delete_shot(name)
        return {"ok": True}

    # ── AI ───────────────────────────────────────────────────────────────────

    @app.post("/api/evaluate")
    def evaluate(body: dict[str, Any] = Body()) -> dict[str, Any]:
        shots = [(name, store.read_shot(name)) for name in body.get("shots", [])[:4]]
        if any(data is None for _, data in shots):
            raise ValueError("Der Screenshot fehlt im Speicher. Füge ihn neu ein.")
        return ai.evaluate(str(body.get("note", "")), known_setups(), shots)

    @app.post("/api/evaluate/prompt")
    def evaluate_prompt(body: dict[str, Any] = Body()) -> dict[str, str]:
        return {"text": ai.evaluation_prompt(str(body.get("note", "")), known_setups(), bool(body.get("shots")))}

    @app.post("/api/evaluate/parse")
    def evaluate_parse(body: dict[str, Any] = Body()) -> dict[str, Any]:
        return ai.parse_evaluation(str(body.get("text", "")))

    def review_input(body: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        entries = entries_since(str(body.get("since", "")))
        return stats.report(entries, str(body.get("unit", "r")), str(body.get("tz", "UTC"))), entries

    @app.post("/api/review")
    def review(body: dict[str, Any] = Body()) -> dict[str, str]:
        return {"text": ai.review(*review_input(body))}

    @app.post("/api/review/prompt")
    def review_prompt(body: dict[str, Any] = Body()) -> dict[str, str]:
        return {"text": ai.review_prompt(*review_input(body))}

    # ── Export ───────────────────────────────────────────────────────────────

    @app.get("/api/export.csv")
    def export_csv() -> Response:
        out = io.StringIO()
        writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
        writer.writerow([title for title, _ in _CSV])
        writer.writerows([_csv_cell(entry[key]) for _, key in _CSV] for entry in store.entries())
        name = f"trading-journal-{datetime.now():%Y-%m-%d}.csv"
        return Response(
            out.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    app.mount("/web", StaticFiles(directory=WEB), name="web")
    return app


def database_url() -> str:
    """The address Vercel stores when a Postgres database is connected, whatever prefix it was given."""
    found = {key: value for key, value in os.environ.items() if value.startswith(("postgres://", "postgresql://"))}
    pooled = [key for key in found if key.endswith(("DATABASE_URL", "POSTGRES_URL"))]
    key = min(pooled, key=lambda name: (name != "DATABASE_URL", name), default=None)
    return found[key] if key else ""


def online_app() -> FastAPI:
    """The journal as a website: Postgres instead of files, and a password."""
    url, password = database_url(), os.environ.get("JOURNAL_PASSWORD", "").strip()
    missing = []
    if not url:
        missing.append("Verbinde in Vercel unter „Storage“ eine Neon-Datenbank mit diesem Projekt.")
    if password and len(password) < MIN_LENGTH:
        missing.append(f"<b>JOURNAL_PASSWORD</b> in den Vercel-Einstellungen braucht mindestens {MIN_LENGTH} Zeichen.")
    if missing:
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app.mount("/web", StaticFiles(directory=WEB), name="web")
        steps = "".join(f"<li>{step}</li>" for step in [*missing, "Starte danach unter „Deployments“ ein „Redeploy“."])
        app.get("/{path:path}")(lambda path: _small_page(f"<h2>Fast fertig</h2><ol>{steps}</ol>", 503))
        return app
    return create_app(PostgresStore(url), online=True, password=password)


def main() -> None:
    load_dotenv(ROOT / ".env")
    port = int(os.environ.get("PORT") or 8501)
    url = f"http://localhost:{port}"
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            print(f"\n  Unter {url} läuft das Journal oder ein anderes Programm schon.\n", flush=True)
            if "--open" in sys.argv:
                webbrowser.open(url)
            return
    store = LocalStore(Path(os.environ.get("JOURNAL_DATA") or ROOT / "data"))
    try:
        store.maintain()
    except Exception:
        logger.exception("startup maintenance failed")
    print(f"\n  Trading Journal: {url}\n  Daten: {store.db_path.parent}\n  Beenden mit Strg+C\n", flush=True)
    if "--open" in sys.argv:
        threading.Timer(1.5, webbrowser.open, [url]).start()
    uvicorn.run(create_app(store), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
