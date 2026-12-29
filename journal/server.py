"""Web server for the trading journal. Start with: python -m journal.server"""
from __future__ import annotations

import csv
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

import uvicorn
from dotenv import load_dotenv
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from journal import ai, stats
from journal.store import MISTAKES, MOODS, Conflict, JournalStore

ROOT = Path(__file__).resolve().parents[1]
WEB = Path(__file__).with_name("web")
MAX_BACKUP_BYTES = 2 * 1024**3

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


def create_app(store: JournalStore) -> FastAPI:
    app = FastAPI(title="Trading Journal", docs_url=None, redoc_url=None, openapi_url=None)
    # Only this computer and the person's own Codespace may talk to the journal.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "*.app.github.dev"])

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Other websites cannot send this header, so they cannot change the journal.
        if request.method not in ("GET", "HEAD") and request.headers.get("x-journal") != "1":
            return JSONResponse({"detail": "missing X-Journal header"}, status_code=403)
        response = await call_next(request)
        if not request.url.path.startswith("/shots/"):
            response.headers["Cache-Control"] = "no-cache"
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
        return {"entries": store.entries(), "ai": ai.available(), "moods": MOODS, "mistakes": MISTAKES}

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

    @app.put("/api/shots/{shot_id}")
    def upload(shot_id: str, body: dict[str, Any] = Body()) -> dict[str, str]:
        return {"name": store.add_shot(shot_id, body.get("b64"))}

    @app.get("/shots/{name}")
    def shot(name: str) -> FileResponse:
        path = store.shot_path(name)
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "private, max-age=31536000, immutable"})

    @app.delete("/api/shots/{name}")
    def drop_shot(name: str) -> dict[str, bool]:
        store.delete_shot(name)
        return {"ok": True}

    # ── AI ───────────────────────────────────────────────────────────────────

    @app.post("/api/evaluate")
    def evaluate(body: dict[str, Any] = Body()) -> dict[str, Any]:
        shots = [(name, store.shot_path(name).read_bytes()) for name in body.get("shots", [])[:4]]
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

    # ── Export and backup ────────────────────────────────────────────────────

    def download(data: bytes, media_type: str, ending: str) -> Response:
        name = f"trading-journal-{datetime.now():%Y-%m-%d}.{ending}"
        return Response(data, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/export.csv")
    def export_csv() -> Response:
        out = io.StringIO()
        writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
        writer.writerow([title for title, _ in _CSV])
        writer.writerows([_csv_cell(entry[key]) for _, key in _CSV] for entry in store.entries())
        return download(out.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8", "csv")

    @app.get("/api/backup.zip")
    def backup() -> Response:
        return download(store.export_zip(), "application/zip", "zip")

    @app.post("/api/restore")
    async def restore(request: Request) -> dict[str, Any]:
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_BACKUP_BYTES:
                raise HTTPException(413)
        result = await run_in_threadpool(store.import_zip, bytes(data))
        return {**result, **await run_in_threadpool(state)}

    app.mount("/web", StaticFiles(directory=WEB), name="web")
    return app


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
    store = JournalStore(Path(os.environ.get("JOURNAL_DATA") or ROOT / "data"))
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
