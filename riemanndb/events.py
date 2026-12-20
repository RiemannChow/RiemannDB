"""Idempotent event ingestion. Never store original event identifiers after deletion."""

from __future__ import annotations

import hashlib
import json
import sqlite3


class EventConflictError(ValueError):
    """This event key belongs to a different observation."""


class EventGoneError(ValueError):
    """A retry arrived for an event that is no longer retained."""


def digest(parts: tuple) -> bytes:
    return hashlib.sha256(
        json.dumps(
            parts, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).digest()


def lookup(db: sqlite3.Connection, key: bytes, fingerprint: bytes, cutoff: float) -> int | None:
    row = db.execute("SELECT id,fingerprint FROM memories WHERE event_key=?", (key,)).fetchone()
    if row:
        if row[1] != fingerprint:
            raise EventConflictError("event ID already used with different content")
        return row[0]
    guard = db.execute("SELECT received FROM retired WHERE event_key=?", (key,)).fetchone()
    if guard:
        if guard[0] > cutoff:
            raise EventGoneError("event was removed")
        db.execute("DELETE FROM retired WHERE event_key=?", (key,))
    return None


def redaction(db, identity):
    key = digest(identity)
    marker = db.execute("SELECT observed FROM redactions WHERE digest=?", (key,)).fetchone()
    if marker:
        db.execute("DELETE FROM redactions WHERE digest=?", (key,))
        return marker[0]
    return None


def choose_head(
    db: sqlite3.Connection, fact: str, observed: float, confidence: float, origin=None
) -> bool:
    """After removal, only a strictly later observation can re-establish a fact."""
    if db.execute(
        "SELECT 1 FROM fact_withdrawals WHERE digest=? AND observed>=?",
        (digest(("fact", fact)), observed),
    ).fetchone():
        return False
    removed = redaction(db, ("fact", fact))
    if removed is not None:
        db.execute("INSERT INTO tombstones VALUES(?,?)", (fact, removed))
    marker = db.execute("SELECT observed FROM tombstones WHERE fact=?", (fact,)).fetchone()
    if marker:
        if observed <= marker[0]:
            return False
        db.execute("DELETE FROM tombstones WHERE fact=?", (fact,))
    head = db.execute(
        """SELECT observed,confidence,id,peer,remote_id FROM memories
        LEFT JOIN origins ON id=local_id WHERE fact=? AND active=1""",
        (fact,),
    ).fetchone()
    if head:
        if (observed, confidence) < (head[0], head[1]):
            return False
        if (observed, confidence) == (head[0], head[1]) and (origin or head[3]):
            # Use the same tie-breaker regardless of arrival order on each device.
            local = db.execute("SELECT replica FROM config").fetchone()[0]
            previous = (head[3] or local, head[4] or head[2])
            if (origin or (local, 2**63)) < previous:
                return False
    if head:
        db.execute("UPDATE memories SET active=0 WHERE fact=? AND active=1", (fact,))
    return True
