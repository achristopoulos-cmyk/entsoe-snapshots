"""The archive: response files named by their SHA-256, and a SQLite index of every fetch."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .errors import ConfigError, NothingHeld
from .timeutil import format_instant

SCHEMA_VERSION = "1"
KINDS = ("document", "acknowledgement", "error")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fetches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    query_key TEXT NOT NULL,
    query_name TEXT,
    delivery_day TEXT,
    query_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('document', 'acknowledgement', 'error')),
    http_status INTEGER,
    content_type TEXT,
    received_sha256 TEXT,
    content_sha256 TEXT,
    object_sha256 TEXT,
    size INTEGER,
    new_copy INTEGER NOT NULL DEFAULT 0,
    message TEXT
);
CREATE INDEX IF NOT EXISTS fetches_by_query ON fetches (query_key, fetched_at);
CREATE INDEX IF NOT EXISTS fetches_by_name ON fetches (query_name, delivery_day);
"""


@dataclass(frozen=True)
class Fetch:
    """One row of the index: one attempt to fetch one query."""

    id: int
    query_key: str
    query_name: str | None
    delivery_day: str | None
    query: dict
    fetched_at: str
    kind: str
    http_status: int | None
    content_type: str | None
    received_sha256: str | None
    content_sha256: str | None
    object_sha256: str | None
    size: int | None
    new_copy: bool
    message: str | None

    @property
    def held(self) -> bool:
        return self.object_sha256 is not None


def _row_to_fetch(row: sqlite3.Row) -> Fetch:
    return Fetch(
        id=row["id"],
        query_key=row["query_key"],
        query_name=row["query_name"],
        delivery_day=row["delivery_day"],
        query=json.loads(row["query_json"]),
        fetched_at=row["fetched_at"],
        kind=row["kind"],
        http_status=row["http_status"],
        content_type=row["content_type"],
        received_sha256=row["received_sha256"],
        content_sha256=row["content_sha256"],
        object_sha256=row["object_sha256"],
        size=row["size"],
        new_copy=bool(row["new_copy"]),
        message=row["message"],
    )


def _extension(content_type: str | None, body: bytes) -> str:
    if body[:4] == b"PK\x03\x04":
        return "zip"
    if content_type and "xml" in content_type.lower():
        return "xml"
    if body.lstrip()[:1] == b"<":
        return "xml"
    return "bin"


class Store:
    """An archive folder: `objects/` holds each distinct response once, `index.sqlite` holds every fetch."""

    def __init__(self, root: str | os.PathLike) -> None:
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.objects.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.root / "index.sqlite")
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)
        stored = self._db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if stored is None:
            self._db.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
            self._db.commit()
        elif stored["value"] != SCHEMA_VERSION:
            raise ConfigError(
                f"{self.root} was written by a different version of entsoe-snapshots "
                f"(index schema {stored['value']}, this version reads {SCHEMA_VERSION})"
            )

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _object_path(self, sha: str, extension: str) -> Path:
        return self.objects / sha[:2] / f"{sha}.{extension}"

    def object_path(self, fetch: Fetch) -> Path:
        if fetch.object_sha256 is None:
            raise NothingHeld(f"fetch {fetch.id} has no stored copy")
        matches = list((self.objects / fetch.object_sha256[:2]).glob(f"{fetch.object_sha256}.*"))
        if not matches:
            raise NothingHeld(f"the copy for fetch {fetch.id} is missing from {self.objects}")
        return matches[0]

    def read(self, fetch: Fetch) -> bytes:
        data = self.object_path(fetch).read_bytes()
        if hashlib.sha256(data).hexdigest() != fetch.object_sha256:
            raise NothingHeld(f"the copy for fetch {fetch.id} no longer matches its SHA-256")
        return data

    def _write_object(self, sha: str, extension: str, body: bytes) -> None:
        path = self._object_path(sha, extension)
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".incoming-")
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(body)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, path)
        except BaseException:
            if os.path.exists(temp):
                os.unlink(temp)
            raise

    def last_held(self, query_key: str) -> Fetch | None:
        row = self._db.execute(
            "SELECT * FROM fetches WHERE query_key = ? AND object_sha256 IS NOT NULL "
            "ORDER BY fetched_at DESC, id DESC LIMIT 1",
            (query_key,),
        ).fetchone()
        return _row_to_fetch(row) if row else None

    def add_response(
        self,
        *,
        query_key: str,
        query: dict,
        name: str | None,
        delivery_day: str | None,
        fetched_at: datetime,
        kind: str,
        http_status: int,
        content_type: str,
        body: bytes,
        content_sha256: str,
        message: str | None = None,
    ) -> Fetch:
        """Index a response. A new copy is written unless it matches the last one held for this query."""
        if kind not in ("document", "acknowledgement"):
            raise ValueError(f"kind {kind!r} carries no response")
        received = hashlib.sha256(body).hexdigest()
        previous = self.last_held(query_key)
        if previous is not None and previous.content_sha256 == content_sha256:
            object_sha, new_copy = previous.object_sha256, False
        else:
            self._write_object(received, _extension(content_type, body), body)
            object_sha, new_copy = received, True
        return self._insert(
            query_key, query, name, delivery_day, fetched_at, kind, http_status,
            content_type, received, content_sha256, object_sha, len(body), new_copy, message,
        )

    def add_error(
        self,
        *,
        query_key: str,
        query: dict,
        name: str | None,
        delivery_day: str | None,
        fetched_at: datetime,
        message: str,
        http_status: int | None = None,
        content_type: str | None = None,
    ) -> Fetch:
        """Index an attempt that brought back nothing to keep. The gap stays a gap."""
        return self._insert(
            query_key, query, name, delivery_day, fetched_at, "error", http_status,
            content_type, None, None, None, None, False, message,
        )

    def _insert(self, *values: object) -> Fetch:
        (query_key, query, name, day, fetched_at, kind, status, ctype,
         received, content, obj, size, new_copy, message) = values
        cursor = self._db.execute(
            "INSERT INTO fetches (query_key, query_name, delivery_day, query_json, fetched_at, kind, "
            "http_status, content_type, received_sha256, content_sha256, object_sha256, size, "
            "new_copy, message) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                query_key, name, day, json.dumps(query, sort_keys=True), format_instant(fetched_at),
                kind, status, ctype, received, content, obj, size, int(bool(new_copy)), message,
            ),
        )
        self._db.commit()
        return self.get(cursor.lastrowid)

    def get(self, fetch_id: int) -> Fetch:
        row = self._db.execute("SELECT * FROM fetches WHERE id = ?", (fetch_id,)).fetchone()
        if row is None:
            raise NothingHeld(f"there is no fetch {fetch_id} in this archive")
        return _row_to_fetch(row)

    def fetches(self, query_key: str | None = None, *, name: str | None = None,
                delivery_day: str | None = None) -> list[Fetch]:
        clauses, args = [], []
        if query_key is not None:
            clauses.append("query_key = ?")
            args.append(query_key)
        if name is not None:
            clauses.append("query_name = ?")
            args.append(name)
        if delivery_day is not None:
            clauses.append("delivery_day = ?")
            args.append(delivery_day)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._db.execute(f"SELECT * FROM fetches {where} ORDER BY fetched_at, id", args)
        return [_row_to_fetch(row) for row in rows]

    def query_keys(self, *, name: str | None = None, delivery_day: str | None = None) -> list[str]:
        seen: dict[str, None] = {}
        for fetch in self.fetches(name=name, delivery_day=delivery_day):
            seen.setdefault(fetch.query_key, None)
        return list(seen)

    def as_of(self, query_key: str, instant: datetime) -> Fetch:
        """The copy that was held for this query at `instant`: the newest one fetched at or before it."""
        stamp = format_instant(instant)
        row = self._db.execute(
            "SELECT * FROM fetches WHERE query_key = ? AND object_sha256 IS NOT NULL "
            "AND fetched_at <= ? ORDER BY fetched_at DESC, id DESC LIMIT 1",
            (query_key, stamp),
        ).fetchone()
        if row is not None:
            return _row_to_fetch(row)
        first = self._db.execute(
            "SELECT fetched_at FROM fetches WHERE query_key = ? AND object_sha256 IS NOT NULL "
            "ORDER BY fetched_at, id LIMIT 1",
            (query_key,),
        ).fetchone()
        if first is None:
            raise NothingHeld("this archive holds no copy of that query")
        raise NothingHeld(
            f"nothing was held for that query at {stamp}. The first copy in this archive was "
            f"fetched at {first['fetched_at']}, and nothing before it can be recovered."
        )

    def held(self, query_key: str) -> list[Fetch]:
        return [f for f in self.fetches(query_key) if f.held]
