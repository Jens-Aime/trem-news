"""
Journal storage: entries in a local SQLite file, screenshots as image files.

Everything lives in one data folder, which git ignores:
  journal.db   entries, one JSON body per row
  shots/       screenshots, named by random id
  backups/     one copy of journal.db per day, the newest 14
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import math
import os
import re
import sqlite3
import time
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MOODS = ["ruhig", "überzeugt", "unsicher", "ängstlich", "FOMO", "gierig", "Revanche", "ungeduldig", "müde"]
MISTAKES = ["Zu früh rein", "Zu spät rein", "Zu früh raus", "Stop verschoben", "Ohne Stop", "Zu großes Risiko", "Kein Setup", "Overtrading"]
STATUSES = ("offen", "gewinn", "verlust", "be")
PRICES = ("entry", "stop", "target", "exit")

MAX_IMAGE_BYTES = 20 * 1024 * 1024
BACKUPS_KEPT = 14
TRASH_DAYS = 30

_ID = re.compile(r"[0-9a-f]{32}")
_SHOT = re.compile(r"[0-9a-f]{32}\.(png|jpg|webp|gif)")


class Conflict(Exception):
    """The entry changed since the browser loaded it."""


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


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _choice(value: Any, allowed: tuple[str, ...] | list[str]) -> str:
    return value if isinstance(value, str) and value in allowed else ""


def _result(value: Any, status: str) -> float | None:
    """A result in R or money: none while open, sign given by win or loss."""
    number = _number(value)
    if number is None or status == "offen":
        return None
    if status == "gewinn":
        return abs(number)
    if status == "verlust":
        return -abs(number)
    return number


def clean(raw: dict[str, Any]) -> dict[str, Any]:
    """Reduce input to the known fields with valid values. Missing fields get defaults."""
    status = _choice(raw.get("status"), STATUSES) or "offen"
    try:
        at = datetime.fromisoformat(str(raw.get("at")).replace("Z", "+00:00"))
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        at = at.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        at = datetime.now(timezone.utc)

    ai = raw.get("ai") if isinstance(raw.get("ai"), dict) else {}
    ai = {k: _text(ai.get(k), 1200) for k in ("chart", "zustand", "hinweis")}
    shots = raw.get("shots") if isinstance(raw.get("shots"), list) else []
    mistakes = raw.get("mistakes") if isinstance(raw.get("mistakes"), list) else []
    mistakes = list(dict.fromkeys(filter(None, (_text(m, 40) for m in mistakes))))[:12]

    return {
        "note": _text(raw.get("note"), 20_000),
        "setup": _text(raw.get("setup"), 80),
        "market": _text(raw.get("market"), 40),
        "tf": _text(raw.get("tf"), 12),
        "dir": _choice(raw.get("dir"), ("long", "short")),
        "mood": _choice(raw.get("mood"), MOODS),
        **{name: _number(raw.get(name)) for name in PRICES},
        "status": status,
        "r": _result(raw.get("r"), status),
        "pnl": _result(raw.get("pnl"), status),
        "plan": _choice(raw.get("plan"), ("ja", "teils", "nein")),
        "mistakes": mistakes,
        "lesson": _text(raw.get("lesson"), 20_000),
        "at": at.isoformat(),
        "shots": list(dict.fromkeys(s for s in shots if isinstance(s, str) and _SHOT.fullmatch(s)))[:12],
        "ai": ai if any(ai.values()) else None,
    }


class JournalStore:
    def __init__(self, data_dir: Path) -> None:
        self.db_path = data_dir / "journal.db"
        self.shots_dir = data_dir / "shots"
        self.backups_dir = data_dir / "backups"
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(exist_ok=True)
        with closing(self._connect()) as con, con:
            con.execute("CREATE TABLE IF NOT EXISTS entries (id TEXT PRIMARY KEY, at TEXT NOT NULL, body TEXT NOT NULL)")
            columns = {row[1] for row in con.execute("PRAGMA table_info(entries)")}
            if "rev" not in columns:
                con.execute("ALTER TABLE entries ADD COLUMN rev INTEGER NOT NULL DEFAULT 1")
            if "deleted_at" not in columns:
                con.execute("ALTER TABLE entries ADD COLUMN deleted_at TEXT")

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=10)
        con.execute("PRAGMA synchronous = FULL")
        return con

    # ── Entries ──────────────────────────────────────────────────────────────

    def entries(self) -> list[dict[str, Any]]:
        """All entries, newest first. Bodies from older versions gain the newer fields."""
        with closing(self._connect()) as con:
            rows = con.execute(
                "SELECT id, rev, body FROM entries WHERE deleted_at IS NULL ORDER BY at DESC, rowid DESC"
            ).fetchall()
        return [{**clean(json.loads(body)), "id": entry_id, "rev": rev} for entry_id, rev, body in rows]

    def save(self, entry_id: str, raw: dict[str, Any], rev: int | None = None) -> None:
        """Create or replace an entry, then drop screenshots it no longer uses.

        With rev, the save only succeeds if the stored entry still has that revision.
        """
        self._check_id(entry_id)
        entry = clean(raw)
        missing = [name for name in entry["shots"] if not self.shot_path(name).is_file()]
        if missing:
            raise ValueError("Ein Screenshot fehlt auf der Festplatte. Entferne ihn und füge ihn neu ein.")
        body = json.dumps(entry, ensure_ascii=False)
        with closing(self._connect()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT rev, body, deleted_at FROM entries WHERE id = ?", (entry_id,)).fetchone()
            if rev is not None and (row is None or row[2] is not None or row[0] != rev):
                raise Conflict
            con.execute(
                "INSERT INTO entries (id, at, body) VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "at = excluded.at, body = excluded.body, rev = entries.rev + 1, deleted_at = NULL",
                (entry_id, entry["at"], body),
            )
        for name in set(json.loads(row[1])["shots"] if row else []) - set(entry["shots"]):
            self.delete_shot(name)

    def delete(self, entry_id: str) -> None:
        """Move an entry to the trash. purge() removes it for good after 30 days."""
        self._set_deleted(entry_id, datetime.now(timezone.utc).isoformat())

    def undelete(self, entry_id: str) -> None:
        self._set_deleted(entry_id, None)

    def _set_deleted(self, entry_id: str, when: str | None) -> None:
        self._check_id(entry_id)
        with closing(self._connect()) as con, con:
            con.execute("UPDATE entries SET deleted_at = ? WHERE id = ?", (when, entry_id))

    @staticmethod
    def _check_id(entry_id: Any) -> None:
        if not isinstance(entry_id, str) or not _ID.fullmatch(entry_id):
            raise ValueError("invalid id")

    # ── Screenshots ──────────────────────────────────────────────────────────

    def add_shot(self, shot_id: str, data_b64: Any) -> str:
        """Store a base64 image and return its file name."""
        try:
            data = base64.b64decode(data_b64, validate=True)
        except (binascii.Error, TypeError, ValueError) as exc:
            raise ValueError("invalid image data") from exc
        return self._write_shot(shot_id, data)

    def _write_shot(self, shot_id: str, data: bytes) -> str:
        self._check_id(shot_id)
        ext = _image_ext(data)
        if ext is None:
            raise ValueError("unsupported image type")
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("image too large")
        path = self.shots_dir / f"{shot_id}.{ext}"
        # Write beside the target and rename, so a crash never leaves half an image.
        partial = path.with_suffix(".part")
        with open(partial, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(partial, path)
        return path.name

    def shot_path(self, name: str) -> Path:
        if not isinstance(name, str) or not _SHOT.fullmatch(name):
            raise ValueError("invalid screenshot name")
        return self.shots_dir / name

    def delete_shot(self, name: str) -> None:
        """Remove a screenshot unless a saved or trashed entry still uses it."""
        path = self.shot_path(name)
        if name not in self._used_shots():
            path.unlink(missing_ok=True)

    def _used_shots(self) -> set[str]:
        with closing(self._connect()) as con:
            return {name for (body,) in con.execute("SELECT body FROM entries") for name in json.loads(body)["shots"]}

    # ── Upkeep, backup, restore ──────────────────────────────────────────────

    def maintain(self) -> None:
        """Run at startup: empty old trash, remove abandoned images, back up once a day."""
        limit = (datetime.now(timezone.utc) - timedelta(days=TRASH_DAYS)).isoformat()
        with closing(self._connect()) as con, con:
            con.execute("DELETE FROM entries WHERE deleted_at < ?", (limit,))
        used, oldest = self._used_shots(), time.time() - TRASH_DAYS * 86400
        for path in self.shots_dir.iterdir():
            if path.name not in used and path.stat().st_mtime < oldest:
                path.unlink(missing_ok=True)

        target = self.backups_dir / f"journal-{datetime.now():%Y-%m-%d}.db"
        if not target.exists():
            partial = target.with_suffix(".part")
            partial.unlink(missing_ok=True)
            with closing(self._connect()) as con, closing(sqlite3.connect(partial)) as copy:
                con.backup(copy)
            os.replace(partial, target)
        for path in sorted(self.backups_dir.glob("journal-*.db"))[:-BACKUPS_KEPT]:
            path.unlink()

    def export_zip(self) -> bytes:
        """Everything in one file: entries.json and the screenshots they use."""
        entries = self.entries()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("entries.json", json.dumps(entries, ensure_ascii=False, indent=1))
            for name in dict.fromkeys(name for entry in entries for name in entry["shots"]):
                if self.shot_path(name).is_file():
                    archive.write(self.shot_path(name), f"shots/{name}", zipfile.ZIP_STORED)
        return buffer.getvalue()

    def import_zip(self, data: bytes) -> dict[str, int]:
        """Add the entries of a backup. Entries that already exist stay as they are."""
        invalid = ValueError("Das ist keine Backup-Datei dieses Journals.")
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
            incoming = json.loads(archive.read("entries.json"))
        except (zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise invalid from exc
        if not isinstance(incoming, list) or not all(isinstance(entry, dict) for entry in incoming):
            raise invalid
        existing = {entry["id"] for entry in self.entries()}
        added = skipped = 0
        for raw in incoming:
            entry_id = raw.get("id")
            if entry_id in existing or not isinstance(entry_id, str) or not _ID.fullmatch(entry_id):
                skipped += 1
                continue
            entry = clean(raw)
            shots = []
            for name in entry["shots"]:
                try:
                    if archive.getinfo(f"shots/{name}").file_size <= MAX_IMAGE_BYTES:
                        shots.append(self._write_shot(name.split(".")[0], archive.read(f"shots/{name}")))
                except (KeyError, ValueError, zipfile.BadZipFile):
                    continue
            self.save(entry_id, {**entry, "shots": shots})
            existing.add(entry_id)
            added += 1
        return {"added": added, "skipped": skipped}
