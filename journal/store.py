"""
Journal storage: entries in a local SQLite file, screenshots as image files.

Everything lives in one data folder, which git ignores.
"""
from __future__ import annotations

import base64
import binascii
import json
import math
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MOODS = ["ruhig", "überzeugt", "unsicher", "ängstlich", "FOMO", "gierig", "Revanche", "ungeduldig", "müde"]
STATUSES = ("offen", "gewinn", "verlust", "be")
MAX_IMAGE_BYTES = 20 * 1024 * 1024

_ENTRY_ID = re.compile(r"[0-9a-f]{32}")
_SHOT = re.compile(r"[0-9a-f]{32}\.(png|jpg|webp|gif)")


def _image_ext(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _text(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _clean(raw: dict[str, Any]) -> dict[str, Any]:
    """Reduce browser input to the known fields with valid values."""
    status = raw.get("status") if raw.get("status") in STATUSES else "offen"

    r = raw.get("r")
    if status == "offen" or isinstance(r, bool) or not isinstance(r, (int, float)) or not math.isfinite(r):
        r = None
    elif status == "gewinn":
        r = abs(r)
    elif status == "verlust":
        r = -abs(r)

    try:
        at = datetime.fromisoformat(str(raw.get("at")).replace("Z", "+00:00"))
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    except ValueError:
        at = datetime.now(timezone.utc)

    ai = raw.get("ai") if isinstance(raw.get("ai"), dict) else {}
    ai = {k: _text(ai.get(k), 1200) for k in ("chart", "zustand", "hinweis")}
    shots = raw.get("shots") if isinstance(raw.get("shots"), list) else []

    return {
        "note": _text(raw.get("note"), 20_000),
        "setup": _text(raw.get("setup"), 80),
        "market": _text(raw.get("market"), 40),
        "dir": raw.get("dir") if raw.get("dir") in ("long", "short") else "",
        "mood": raw.get("mood") if raw.get("mood") in MOODS else "",
        "status": status,
        "r": r,
        "at": at.astimezone(timezone.utc).isoformat(),
        "shots": [s for s in shots if isinstance(s, str) and _SHOT.fullmatch(s)][:12],
        "ai": ai if any(ai.values()) else None,
    }


class JournalStore:
    def __init__(self, data_dir: Path) -> None:
        self.db_path = data_dir / "journal.db"
        self.shots_dir = data_dir / "shots"
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as con, con:
            con.execute("CREATE TABLE IF NOT EXISTS entries (id TEXT PRIMARY KEY, at TEXT NOT NULL, body TEXT NOT NULL)")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10)

    def entries(self) -> list[dict[str, Any]]:
        """All entries, newest first."""
        with closing(self._connect()) as con:
            rows = con.execute("SELECT id, body FROM entries ORDER BY at DESC, rowid DESC").fetchall()
        return [{**json.loads(body), "id": entry_id} for entry_id, body in rows]

    def save(self, entry_id: str, raw: dict[str, Any]) -> None:
        """Create or replace an entry and drop screenshots it no longer uses.

        The id comes from the browser, so a repeated request is harmless.
        """
        if not isinstance(entry_id, str) or not _ENTRY_ID.fullmatch(entry_id):
            raise ValueError("invalid entry id")
        entry = _clean(raw)
        old = self._shots_of(entry_id)
        with closing(self._connect()) as con, con:
            con.execute(
                "INSERT INTO entries (id, at, body) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET at = excluded.at, body = excluded.body",
                (entry_id, entry["at"], json.dumps(entry, ensure_ascii=False)),
            )
        for name in set(old) - set(entry["shots"]):
            self.delete_shot(name)

    def delete(self, entry_id: str) -> None:
        shots = self._shots_of(entry_id)
        with closing(self._connect()) as con, con:
            con.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
        for name in shots:
            self.delete_shot(name)

    def _shots_of(self, entry_id: str) -> list[str]:
        with closing(self._connect()) as con:
            row = con.execute("SELECT body FROM entries WHERE id = ?", (entry_id,)).fetchone()
        return json.loads(row[0])["shots"] if row else []

    def add_shot(self, shot_id: str, data_b64: str) -> str:
        """Store a base64 image and return its file name."""
        if not isinstance(shot_id, str) or not _ENTRY_ID.fullmatch(shot_id):
            raise ValueError("invalid screenshot id")
        try:
            data = base64.b64decode(data_b64, validate=True)
        except (binascii.Error, TypeError, ValueError) as exc:
            raise ValueError("invalid image data") from exc
        ext = _image_ext(data)
        if ext is None:
            raise ValueError("unsupported image type")
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("image too large")
        name = f"{shot_id}.{ext}"
        (self.shots_dir / name).write_bytes(data)
        return name

    def shot_path(self, name: str) -> Path:
        if not isinstance(name, str) or not _SHOT.fullmatch(name):
            raise ValueError("invalid screenshot name")
        return self.shots_dir / name

    def delete_shot(self, name: str) -> None:
        self.shot_path(name).unlink(missing_ok=True)
