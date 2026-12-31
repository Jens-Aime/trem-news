"""
Journal storage. Two places, one behaviour:

  LocalStore      on this computer: entries in data/journal.db (SQLite), screenshots in
                  data/shots/, a daily copy of the entries in data/backups/
  PostgresStore   online: entries and screenshots in a Postgres database
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

logger = logging.getLogger(__name__)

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


class StoreDown(Exception):
    """The online database does not answer."""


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
    """Everything both places share. A subclass supplies the database and the screenshots."""

    order = "rowid"  # column that grows with every new entry
    lock_row = ""

    @contextmanager
    def _db(self, write: bool = False) -> Iterator[Callable[..., list[tuple]]]:
        """A transaction. Yields run(sql, *values) -> rows; leaving with an error undoes it."""
        raise NotImplementedError

    # ── Entries ──────────────────────────────────────────────────────────────

    def entries(self) -> list[dict[str, Any]]:
        """All entries, newest first. Bodies from older versions gain the newer fields."""
        with self._db() as run:
            rows = run(f"SELECT id, rev, body FROM entries WHERE deleted_at IS NULL ORDER BY {self.order} DESC")
        found = [{**clean(json.loads(body)), "id": entry_id, "rev": rev} for entry_id, rev, body in rows]
        return sorted(found, key=lambda e: datetime.fromisoformat(e["at"]), reverse=True)

    def save(self, entry_id: str, raw: dict[str, Any], rev: int | None = None) -> None:
        """Create or replace an entry, then drop screenshots it no longer uses.

        With rev, the save only succeeds if the stored entry still has that revision.
        """
        self._check_id(entry_id)
        entry = clean(raw)
        if not all(self.has_shot(name) for name in entry["shots"]):
            raise ValueError("Ein Screenshot fehlt im Speicher. Entferne ihn und füge ihn neu ein.")
        with self._db(write=True) as run:
            row = next(iter(run(f"SELECT rev, body, deleted_at FROM entries WHERE id = ? {self.lock_row}", entry_id)), None)
            if rev is not None and (row is None or row[2] is not None or row[0] != rev):
                raise Conflict
            run(
                "INSERT INTO entries (id, at, body) VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "at = excluded.at, body = excluded.body, rev = entries.rev + 1, deleted_at = NULL",
                entry_id, entry["at"], json.dumps(entry, ensure_ascii=False),
            )
        for name in set(json.loads(row[1])["shots"] if row else []) - set(entry["shots"]):
            self.delete_shot(name)

    def restore(self, entry_id: str, raw: dict[str, Any]) -> bool:
        """Add an entry from a backup. An entry that already exists stays as it is."""
        self._check_id(entry_id)
        with self._db() as run:
            if run("SELECT 1 FROM entries WHERE id = ? AND deleted_at IS NULL", entry_id):
                return False
        self.save(entry_id, raw)
        return True

    def delete(self, entry_id: str) -> None:
        """Move an entry to the trash. maintain() removes it for good after 30 days."""
        self._set_deleted(entry_id, datetime.now(timezone.utc).isoformat())

    def undelete(self, entry_id: str) -> None:
        self._set_deleted(entry_id, None)

    def _set_deleted(self, entry_id: str, when: str | None) -> None:
        self._check_id(entry_id)
        with self._db(write=True) as run:
            run("UPDATE entries SET deleted_at = ? WHERE id = ?", when, entry_id)

    @staticmethod
    def _check_id(entry_id: Any) -> None:
        if not isinstance(entry_id, str) or not _ID.fullmatch(entry_id):
            raise ValueError("invalid id")

    # ── Screenshots ──────────────────────────────────────────────────────────

    def add_shot(self, shot_id: str, data: bytes) -> str:
        """Store an image and return its name."""
        self._check_id(shot_id)
        ext = _image_ext(data)
        if ext is None:
            raise ValueError("Dieses Format geht nicht. Nimm PNG oder JPEG.")
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("Das Bild ist größer als 20 MB.")
        name = f"{shot_id}.{ext}"
        self._write_shot(name, data)
        return name

    def read_shot(self, name: str) -> bytes | None:
        self._check_shot(name)
        return self._read_shot(name)

    def delete_shot(self, name: str) -> None:
        """Remove a screenshot unless a saved or trashed entry still uses it."""
        self._check_shot(name)
        if name not in self._used_shots():
            self._remove_shot(name)

    @staticmethod
    def _check_shot(name: Any) -> None:
        if not isinstance(name, str) or not _SHOT.fullmatch(name):
            raise ValueError("invalid screenshot name")

    def _used_shots(self) -> set[str]:
        with self._db() as run:
            return {name for (body,) in run("SELECT body FROM entries") for name in json.loads(body)["shots"]}

    def has_shot(self, name: str) -> bool:
        raise NotImplementedError

    def _read_shot(self, name: str) -> bytes | None:
        raise NotImplementedError

    def _write_shot(self, name: str, data: bytes) -> None:
        raise NotImplementedError

    def _remove_shot(self, name: str) -> None:
        raise NotImplementedError

    def _old_shots(self) -> list[str]:
        """Names of the screenshots stored more than 30 days ago."""
        raise NotImplementedError

    # ── Upkeep ───────────────────────────────────────────────────────────────

    def maintain(self) -> None:
        """Run at startup: empty old trash and remove abandoned images."""
        limit = (datetime.now(timezone.utc) - timedelta(days=TRASH_DAYS)).isoformat()
        with self._db(write=True) as run:
            run("DELETE FROM entries WHERE deleted_at < ?", limit)
        for name in set(self._old_shots()) - self._used_shots():
            self._remove_shot(name)


class LocalStore(JournalStore):
    def __init__(self, data_dir: Path) -> None:
        self.db_path = data_dir / "journal.db"
        self.shots_dir = data_dir / "shots"
        self.backups_dir = data_dir / "backups"
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(exist_ok=True)
        with self._db(write=True) as run:
            run("CREATE TABLE IF NOT EXISTS entries (id TEXT PRIMARY KEY, at TEXT NOT NULL, body TEXT NOT NULL)")
            columns = {row[1] for row in run("PRAGMA table_info(entries)")}
            if "rev" not in columns:
                run("ALTER TABLE entries ADD COLUMN rev INTEGER NOT NULL DEFAULT 1")
            if "deleted_at" not in columns:
                run("ALTER TABLE entries ADD COLUMN deleted_at TEXT")

    @contextmanager
    def _db(self, write: bool = False) -> Iterator[Callable[..., list[tuple]]]:
        with closing(sqlite3.connect(self.db_path, timeout=10)) as con, con:
            con.execute("PRAGMA synchronous = FULL")
            if write:
                con.execute("BEGIN IMMEDIATE")
            yield lambda sql, *values: con.execute(sql, values).fetchall()

    def has_shot(self, name: str) -> bool:
        return (self.shots_dir / name).is_file()

    def _read_shot(self, name: str) -> bytes | None:
        return (self.shots_dir / name).read_bytes() if self.has_shot(name) else None

    def _write_shot(self, name: str, data: bytes) -> None:
        # Write beside the target and rename, so a crash never leaves half an image.
        partial = self.shots_dir / f"{name}.part"
        with open(partial, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(partial, self.shots_dir / name)

    def _remove_shot(self, name: str) -> None:
        (self.shots_dir / name).unlink(missing_ok=True)

    def _old_shots(self) -> list[str]:
        oldest = time.time() - TRASH_DAYS * 86400
        return [path.name for path in self.shots_dir.iterdir() if path.stat().st_mtime < oldest]

    def maintain(self) -> None:
        super().maintain()
        target = self.backups_dir / f"journal-{datetime.now():%Y-%m-%d}.db"
        if not target.exists():
            partial = target.with_suffix(".part")
            partial.unlink(missing_ok=True)
            with closing(sqlite3.connect(self.db_path)) as con, closing(sqlite3.connect(partial)) as copy:
                con.backup(copy)
            os.replace(partial, target)
        for path in sorted(self.backups_dir.glob("journal-*.db"))[:-BACKUPS_KEPT]:
            path.unlink()


class PostgresStore(JournalStore):
    order = "seq"
    lock_row = "FOR UPDATE"

    def __init__(self, url: str) -> None:
        from psycopg_pool import ConnectionPool  # only the online version needs the driver

        # Hosted databases close idle connections and sit behind a pooler, which rules out prepared statements.
        self._pool = ConnectionPool(
            url, min_size=0, max_size=4, timeout=15, max_idle=60, open=False,
            check=ConnectionPool.check_connection, kwargs={"prepare_threshold": None, "connect_timeout": 10},
        )
        self._setup_lock = threading.Lock()
        self._is_set_up = False

    def _set_up(self) -> None:
        with self._setup_lock:
            if self._is_set_up:
                return
            self._pool.open()
            with self._pool.connection() as con:
                con.execute("SELECT pg_advisory_xact_lock(841273)")  # two first requests at once
                con.execute(
                    "CREATE TABLE IF NOT EXISTS entries (id TEXT PRIMARY KEY, seq BIGSERIAL, at TEXT NOT NULL, "
                    "body TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1, deleted_at TEXT)"
                )
                con.execute("CREATE TABLE IF NOT EXISTS shots (name TEXT PRIMARY KEY, data BYTEA NOT NULL, added_at TIMESTAMPTZ NOT NULL DEFAULT now())")
                con.execute("CREATE TABLE IF NOT EXISTS failed_logins (ip TEXT NOT NULL, at TIMESTAMPTZ NOT NULL DEFAULT now())")
                con.execute("CREATE TABLE IF NOT EXISTS login (only_row BOOLEAN PRIMARY KEY DEFAULT true CHECK (only_row), secret BYTEA NOT NULL)")
            self._is_set_up = True
        try:
            self.maintain()
        except Exception:
            logger.exception("maintenance failed")

    @contextmanager
    def _db(self, write: bool = False) -> Iterator[Callable[..., list[tuple]]]:
        import psycopg
        import psycopg_pool

        try:
            self._set_up()
            with self._pool.connection() as con:

                def run(sql: str, *values: Any) -> list[tuple]:
                    cursor = con.execute(sql.replace("?", "%s"), values)
                    return cursor.fetchall() if cursor.description else []

                yield run
        except (psycopg.OperationalError, psycopg_pool.PoolTimeout) as exc:
            raise StoreDown(str(exc)) from exc

    def has_shot(self, name: str) -> bool:
        with self._db() as run:
            return bool(run("SELECT 1 FROM shots WHERE name = ?", name))

    def _read_shot(self, name: str) -> bytes | None:
        with self._db() as run:
            rows = run("SELECT data FROM shots WHERE name = ?", name)
        return bytes(rows[0][0]) if rows else None

    def _write_shot(self, name: str, data: bytes) -> None:
        with self._db(write=True) as run:
            run("INSERT INTO shots (name, data) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET data = excluded.data, added_at = now()", name, data)

    def _remove_shot(self, name: str) -> None:
        with self._db(write=True) as run:
            run("DELETE FROM shots WHERE name = ?", name)

    def _old_shots(self) -> list[str]:
        with self._db() as run:
            return [name for (name,) in run("SELECT name FROM shots WHERE added_at < now() - make_interval(days => ?)", TRASH_DAYS)]

    # ── Login ────────────────────────────────────────────────────────────────

    def login_secret(self) -> bytes | None:
        with self._db() as run:
            rows = run("SELECT secret FROM login")
        return bytes(rows[0][0]) if rows else None

    def set_login_secret(self, secret: bytes) -> bool:
        """False when there already is a password: only the first one counts."""
        with self._db(write=True) as run:
            return bool(run("INSERT INTO login (secret) VALUES (?) ON CONFLICT DO NOTHING RETURNING 1", secret))

    def failed_logins(self, ip: str) -> int:
        """Wrong passwords from one address in the last 15 minutes."""
        with self._db() as run:
            return run("SELECT count(*) FROM failed_logins WHERE ip = ? AND at > now() - interval '15 minutes'", ip)[0][0]

    def add_failed_login(self, ip: str) -> None:
        with self._db(write=True) as run:
            run("DELETE FROM failed_logins WHERE at < now() - interval '15 minutes'")
            run("INSERT INTO failed_logins (ip) VALUES (?)", ip)
