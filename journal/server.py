"""Web server for the trading journal. Start with: python -m journal.server"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import uvicorn
from dotenv import load_dotenv
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from journal import ai
from journal.store import JournalStore

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

logger = logging.getLogger(__name__)


def create_app(store: JournalStore) -> FastAPI:
    app = FastAPI(title="Trem News Trading Journal", docs_url=None, redoc_url=None, openapi_url=None)

    def state() -> dict[str, Any]:
        return {"entries": store.entries(), "ai": ai.available()}

    @app.exception_handler(ValueError)
    async def invalid(_request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/")
    def page() -> FileResponse:
        return FileResponse(Path(__file__).with_name("index.html"), headers={"Cache-Control": "no-cache"})

    @app.get("/api/state")
    def read_state() -> dict[str, Any]:
        return state()

    @app.put("/api/entries/{entry_id}")
    def save(entry_id: str, entry: dict[str, Any] = Body()) -> dict[str, Any]:
        store.save(entry_id, entry)
        return state()

    @app.delete("/api/entries/{entry_id}")
    def delete(entry_id: str) -> dict[str, Any]:
        store.delete(entry_id)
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

    def ask(fn, *args):
        try:
            return fn(*args)
        except Exception as exc:
            logger.exception("AI request failed")
            raise HTTPException(502, str(getattr(exc, "message", exc))[:300]) from exc

    @app.post("/api/evaluate")
    def evaluate(body: dict[str, Any] = Body()) -> dict[str, str]:
        known = list(dict.fromkeys(e["setup"] for e in store.entries() if e["setup"]))
        shots = [(name, store.shot_path(name).read_bytes()) for name in body.get("shots", [])[:4]]
        return ask(ai.evaluate, str(body.get("note", "")), known, shots)

    @app.post("/api/patterns")
    def patterns(_body: dict[str, Any] = Body()) -> dict[str, str]:
        return {"text": ask(ai.patterns, store.entries())}

    return app


def main() -> None:
    port = int(os.environ.get("PORT") or 8501)
    print(f"\n  Trading Journal: http://localhost:{port}\n")
    uvicorn.run(create_app(JournalStore(ROOT / "data")), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
