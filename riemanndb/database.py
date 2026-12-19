"""Transactional writer and retrieval API. All operations stay on the device."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Iterable
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import codec, events, recovery, retention, retrieval, schema
from .model import Memory, Point, Policy, finite, priority, unit


def _name(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field} must be nonempty text without NUL")
    return value


def _point(value: Point) -> Point:
    if len(value) != 3:
        raise ValueError("expected a 3D point")
    x, y, z = (finite(v, "coordinate") for v in value)
    if max(abs(x), abs(y), abs(z)) > 1e30:
        raise ValueError("position outside R-tree range")
    return x, y, z


class MemoryDB:
    """One connection per thread. Use as a context manager to close on exit."""

    def __init__(
        self,
        path: str | Path,
        *,
        policy: Policy | None = None,
        backend: str = "auto",
        clock: Callable[[], float] = time.time,
    ):
        self._native = retrieval.select_backend(backend)
        self._indexes: dict[str, retrieval.Index] = {}
        self._clock = clock
        self._db = sqlite3.connect(path, timeout=5, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA synchronous=EXTRA")
            self._db.execute("PRAGMA fullfsync=ON")
            with self._transaction():
                version = self._db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    if (
                        self._db.execute("PRAGMA application_id").fetchone()[0]
                        or self._db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                    ):
                        raise ValueError("refusing to initialize a nonempty SQLite database")
                    for statement in schema.SCHEMA:
                        self._db.execute(statement)
                    self._db.execute(
                        "INSERT INTO config(id,policy) VALUES(1,?)",
                        (json.dumps(asdict(policy or Policy())),),
                    )
                if version in (0, 1):
                    schema.migrate(self._db)
                schema.verify_format(self._db)
                saved = self._db.execute("SELECT policy FROM config").fetchone()[0]
                self.policy = Policy(**json.loads(saved))
                if policy is not None and self.policy != policy:
                    raise ValueError("policy differs from the stored database policy")
        except BaseException:
            self.close()
            raise

    @contextmanager
    def _transaction(self, write: bool = True):
        db = self._db
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self) -> None:
        self._indexes.clear()
        self._db.close()

    @property
    def backend(self) -> str:
        """The active exact-scoring backend."""
        return "rust" if self._native else "python"

    def build_vector_index(self, space: str = "default") -> int:
        """Replace this connection's HNSW snapshot for one space. Return its row count."""
        with self._transaction(write=False) as db:
            index = retrieval.build(db, self._native, _name(space, "space"))
        self._indexes[space] = index
        return index.count

    def drop_vector_index(self, space: str = "default") -> bool:
        """Release a connection-local snapshot without changing SQLite."""
        return self._indexes.pop(space, None) is not None

    def _dimensions(self, space: str, length: int, *, create: bool):
        _name(space, "space")
        row = self._db.execute(
            "SELECT dimensions FROM spaces WHERE name=?", (space,)
        ).fetchone()
        if not row and create:
            self._db.execute("INSERT INTO spaces VALUES (?,?)", (space, length))
        elif row and row[0] != length:
            raise ValueError(f"{space!r} expects {row[0]} dimensions, got {length}")

    def remember(
        self,
        text: str,
        *,
        modality: str = "text",
        payload: bytes = b"",
        metadata: dict[str, Any] | None = None,
        episode: str | None = None,
        vector: Iterable[float] | None = None,
        space: str = "default",
        observed_at: float | None = None,
        position: Point | None = None,
        frame: str = "map",
        fact: str | None = None,
        confidence: float = 1,
        importance: float = 0.5,
        pinned: bool = False,
        source: str = "default",
        event_id: str | None = None,
    ) -> int:
        """Append one observation and return its durable id.

        A fact names a single-valued property. The largest (observed_at,
        confidence, id) wins. Late observations are kept as history.
        """
        _name(source, "source")
        if event_id is not None:
            _name(event_id, "event_id")
        _name(text, "text")
        _name(modality, "modality")
        _name(frame, "frame")
        if fact is not None:
            _name(fact, "fact")
        if episode is not None:
            _name(episode, "episode")
        if not isinstance(payload, bytes) or not isinstance(pinned, bool):
            raise TypeError("payload must be bytes and pinned must be bool")
        if metadata is not None and not isinstance(metadata, dict):
            raise TypeError("metadata must be a JSON object")
        meta = json.dumps(
            metadata or {}, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        confidence = unit(confidence, "confidence")
        importance = unit(importance, "importance")
        xyz = _point(position) if position is not None else (None, None, None)
        embedding = codec.normalize(vector) if vector is not None else None
        blob = codec.pack(embedding) if embedding else None
        model = _name(space, "space") if embedding else None
        strings = (text, modality, meta, frame, fact, episode, model)
        size = (
            128 + sum(len(s.encode()) for s in strings if s) + len(payload) + len(blob or b"")
        )
        base = priority(importance, confidence, 0)
        if observed_at is not None:
            observed_at = finite(observed_at, "observed_at")
        checksum = hashlib.sha256(payload).digest() if payload else None
        event_key = fingerprint = None
        if event_id is not None:
            event_key = events.digest((source, event_id))
            # An omitted timestamp stays omitted for retries, even after restart.
            fingerprint = events.digest(
                (
                    text,
                    modality,
                    json.loads(meta),
                    frame,
                    xyz,
                    fact,
                    episode,
                    model,
                    observed_at,
                    confidence,
                    importance,
                    pinned,
                    checksum.hex() if checksum else None,
                    hashlib.sha256(blob).hexdigest() if blob else None,
                )
            )
            size += 64

        with self._transaction() as db:
            now = finite(self._clock(), "clock")
            retention.expire(db, self.policy, now)
            if event_key is not None:
                existing = events.lookup(db, event_key, fingerprint)
                if existing is not None:
                    return existing
            observed = now if observed_at is None else observed_at
            expires = self.policy.expiry(base, now, pinned)
            if embedding:
                self._dimensions(space, len(embedding), create=True)
            active = fact is None or events.choose_head(db, fact, observed, confidence)
            cursor = db.execute(
                """INSERT INTO memories
                (text,modality,observed,x,y,z,frame,episode,metadata,fact,active,confidence,
                 importance,pinned,touched,base,expires,space,vector,size,digest,event_key,fingerprint,received)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    text,
                    modality,
                    observed,
                    *xyz,
                    frame,
                    episode,
                    meta,
                    fact,
                    active,
                    confidence,
                    importance,
                    pinned,
                    now,
                    base,
                    expires,
                    model,
                    blob,
                    size,
                    checksum,
                    event_key,
                    fingerprint,
                    now if event_key else None,
                ),
            )
            key = cursor.lastrowid
            db.execute("INSERT INTO words(rowid,body) VALUES(?,?)", (key, codec.tokens(text)))
            if payload:
                db.execute("INSERT INTO media(id,payload) VALUES(?,?)", (key, payload))
            retention.maintain(db, self.policy, now, writing=key)
            return key

    def _snapshot(self, row: sqlite3.Row, now: float, similarity: float | None) -> Memory:
        strength = self.policy.strength(row["base"], row["touched"], now)
        score = retrieval.score(strength, similarity)
        return Memory(
            id=row["id"],
            text=row["text"],
            modality=row["modality"],
            observed_at=row["observed"],
            position=None if row["x"] is None else (row["x"], row["y"], row["z"]),
            frame=row["frame"],
            episode=row["episode"],
            metadata=json.loads(row["metadata"]),
            fact=row["fact"],
            current=bool(row["active"]),
            confidence=row["confidence"],
            importance=row["importance"],
            pinned=bool(row["pinned"]),
            hits=row["hits"],
            strength=strength,
            score=score,
            similarity=similarity,
            space=row["space"],
            cold=bool(row["cold"]),
            size_bytes=row["size"],
        )

    def search(
        self,
        text: str | None = None,
        *,
        vector: Iterable[float] | None = None,
        space: str = "default",
        near: Point | None = None,
        radius: float | None = None,
        frame: str = "map",
        since: float | None = None,
        until: float | None = None,
        fact: str | None = None,
        modality: str | None = None,
        episode: str | None = None,
        history: bool = False,
        limit: int = 10,
        reinforce: bool = True,
        approximate: bool = False,
        ef_search: int = 512,
    ) -> list[Memory]:
        """Intersect filters and return top hits. Time and Euclidean radius are inclusive."""
        if type(approximate) is not bool:
            raise TypeError("approximate must be a bool")
        if type(ef_search) is not int or not 1 <= ef_search <= 768:
            raise ValueError("ef_search must be an integer from 1 to 768")
        if approximate and vector is None:
            raise ValueError("approximate search requires a vector")
        if type(limit) is not int or limit <= 0:
            raise ValueError("limit must be a positive integer")
        if (near is None) != (radius is None):
            raise ValueError("near and radius must be given together")
        if since is not None:
            since = finite(since, "since")
        if until is not None:
            until = finite(until, "until")
        if since is not None and until is not None and since > until:
            raise ValueError("since cannot exceed until")

        clauses = []
        args = []
        if not history:
            clauses.append("active=1")
        for predicate, value in (
            ("fact=?", fact),
            ("modality=?", modality),
            ("episode=?", episode),
            ("observed>=?", since),
            ("observed<=?", until),
        ):
            if value is not None:
                clauses.append(predicate)
                args.append(value)
        if text is not None:
            clauses.append("id IN (SELECT rowid FROM words WHERE words MATCH ?)")
            args.append(codec.phrase(_name(text, "text")))
        if near is not None:
            near = _point(near)
            radius = finite(radius, "radius")
            if radius < 0:
                raise ValueError("radius cannot be negative")
            clauses.append("""frame=? AND id IN (SELECT id FROM points
                WHERE x0<=? AND x1>=? AND y0<=? AND y1>=? AND z0<=? AND z1>=?)""")
            args.append(_name(frame, "frame"))
            for coord in near:
                args.extend([coord + radius, coord - radius])
        query = codec.normalize(vector) if vector is not None else None
        if query:
            clauses.append("space=?")
            args.append(space)

        with self._transaction(write=reinforce) as db:
            now = finite(self._clock(), "clock")
            clauses.append("(expires IS NULL OR expires>?)")
            args.append(now)
            if query:
                self._dimensions(space, len(query), create=False)
            index = self._indexes.get(space) if approximate else None
            if approximate and index is None:
                raise RuntimeError("call build_vector_index(space) before approximate search")
            winners = retrieval.top_k(
                db,
                where=" AND ".join(clauses),
                args=args,
                near=near,
                radius=radius,
                query=query,
                policy=self.policy,
                now=now,
                limit=limit,
                native=self._native,
                index=index,
                ef_search=ef_search,
            )
            hits = [self._snapshot(row, now, sim) for row, sim in winners]
            if reinforce:
                for item in hits:
                    base = priority(item.importance, item.confidence, item.hits + 1)
                    db.execute(
                        "UPDATE memories SET hits=hits+1,base=?,touched=?,expires=? WHERE id=?",
                        (base, now, self.policy.expiry(base, now, item.pinned), item.id),
                    )
            return hits

    def get(self, key: int) -> Memory | None:
        """Inspect a non-expired record by id, including history, without reinforcement."""
        now = finite(self._clock(), "clock")
        row = self._db.execute(
            "SELECT * FROM memories WHERE id=? AND (expires IS NULL OR expires>?)", (key, now)
        ).fetchone()
        return self._snapshot(row, now, None) if row else None

    def read_payload(self, key: int) -> bytes:
        """Load original bytes. Return b'' for text-only records, raise KeyError if gone."""
        now = finite(self._clock(), "clock")
        row = self._db.execute(
            """SELECT payload,compressed,digest FROM memories LEFT JOIN media USING(id)
               WHERE id=? AND (expires IS NULL OR expires>?)""",
            (key, now),
        ).fetchone()
        if row is None:
            raise KeyError(key)
        return recovery.unpack_payload(*row)

    def forget(self, key: int) -> bool:
        """Explicit deletion also applies to pins. Never promotes an obsolete fact."""
        with self._transaction() as db:
            return db.execute("DELETE FROM memories WHERE id=?", (key,)).rowcount == 1

    def maintain(self) -> dict[str, int]:
        """Run the same expiration, cooling and pressure pass as a write."""
        with self._transaction() as db:
            return retention.maintain(db, self.policy, finite(self._clock(), "clock"))

    def stats(self) -> dict[str, int]:
        """Resident records, including expired ones awaiting cleanup."""
        row = self._db.execute(
            "SELECT count(*),coalesce(sum(cold),0),(SELECT used FROM config) FROM memories"
        ).fetchone()
        return {
            "records": row[0],
            "cold": row[1],
            "used_bytes": row[2],
            "budget_bytes": self.policy.budget_bytes,
        }

    def compact(self) -> None:
        """Rebuild the SQLite file to return free pages to disk. Requires temporary space."""
        self._db.execute("VACUUM")

    def health_check(self) -> dict:
        """Report SQLite quick-check and runtime settings without reading media."""
        with self._transaction(write=False) as db:
            check = db.execute("PRAGMA quick_check").fetchone()[0]
            return {
                "ok": check == "ok",
                "quick_check": check,
                "schema_version": db.execute("PRAGMA user_version").fetchone()[0],
                "journal_mode": db.execute("PRAGMA journal_mode").fetchone()[0],
                "synchronous": db.execute("PRAGMA synchronous").fetchone()[0],
                "page_bytes": db.execute("PRAGMA page_count").fetchone()[0]
                * db.execute("PRAGMA page_size").fetchone()[0],
                **self.stats(),
            }

    def check_integrity(self) -> bool:
        """Run full checks. Raise on corruption, including index or payload mismatch."""
        with self._transaction() as db:
            return recovery.check(db)

    def rebuild_indexes(self) -> None:
        """Recreate derived text and spatial indexes, rolling back on any error."""
        with self._transaction() as db:
            recovery.rebuild(db)

    def backup(self, destination: str | Path) -> Path:
        """Publish a verified snapshot without replacing an existing path."""
        return recovery.snapshot(self._db, destination)

    @staticmethod
    def restore(backup: str | Path, destination: str | Path) -> Path:
        """Restore into a new path, leaving both the backup and any live DB intact."""
        with closing(
            sqlite3.connect(Path(backup).resolve(strict=True).as_uri() + "?mode=ro", uri=True)
        ) as source:
            return recovery.snapshot(source, destination)
