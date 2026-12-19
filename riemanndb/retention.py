"""Maintenance operations. The caller owns the transaction and writer lock."""

from __future__ import annotations

import sqlite3
import zlib

from . import codec
from .model import Policy


class CapacityError(Exception):
    """The write would displace pinned or more valuable memories."""


def _cool(db: sqlite3.Connection, key: int) -> int:
    row = db.execute(
        """SELECT vector,payload FROM memories LEFT JOIN media USING(id)
           WHERE id=? AND cold=0""",
        (key,),
    ).fetchone()
    vector, data = row
    saved = 0
    if vector:
        packed = codec.quantize(vector)
        saved += len(vector) - len(packed)
        vector = packed
    if data:
        packed = zlib.compress(data)
        if len(packed) < len(data):
            db.execute("UPDATE media SET payload=?,compressed=1 WHERE id=?", (packed, key))
            saved += len(data) - len(packed)
    db.execute(
        "UPDATE memories SET cold=1,vector=?,size=size-? WHERE id=?", (vector, saved, key)
    )
    return saved


def expire(db: sqlite3.Connection, policy: Policy, now: float) -> int:
    expired = db.execute("DELETE FROM memories WHERE expires<=?", (now,)).rowcount
    db.execute("DELETE FROM retired WHERE received<=?", (now - policy.retry_window_s,))
    return expired


def maintain(
    db: sqlite3.Connection, policy: Policy, now: float, writing: int | None = None
) -> dict[str, int]:
    expired = expire(db, policy, now) if writing is None else 0
    saved = cooled = evicted = 0
    # Materialize only small batches of keys, never a batch of media blobs.
    while True:
        keys = db.execute(
            "SELECT id FROM memories WHERE cold=0 AND touched<=? LIMIT 64",
            (now - policy.cold_after_s,),
        ).fetchall()
        if not keys:
            break
        for (key,) in keys:
            saved += _cool(db, key)
            cooled += 1

    used = db.execute("SELECT used FROM config").fetchone()[0]
    while used > policy.budget_bytes:
        row = db.execute(
            "SELECT id FROM memories WHERE cold=0 ORDER BY touched,id LIMIT 1"
        ).fetchone()
        if not row:
            break
        gain = _cool(db, row[0])
        used -= gain
        saved += gain
        cooled += 1

    if used > policy.budget_bytes:
        # Evict historical versions first. Never silently accept a self-evicting write.
        db.create_function("strength", 2, lambda base, t: policy.strength(base, t, now))
        candidates = db.execute(
            """SELECT id,size FROM memories WHERE pinned=0
               ORDER BY active, strength(base,touched), observed, id"""
        ).fetchall()
        for key, size in candidates:
            if key == writing:
                raise CapacityError("new memory would be evicted; transaction rolled back")
            db.execute("DELETE FROM memories WHERE id=?", (key,))
            evicted += 1
            used -= size
            if used <= policy.budget_bytes:
                break
        if used > policy.budget_bytes:
            raise CapacityError("pinned memories exceed the budget; transaction rolled back")
    return {"expired": expired, "cooled": cooled, "saved_bytes": saved, "evicted": evicted}
