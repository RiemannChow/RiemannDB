"""Maintenance operations. The caller owns the transaction and writer lock."""

from __future__ import annotations

import sqlite3
import zlib

from . import codec
from .model import Policy

TIERS = ("hot", "warm", "cold", "archive")


class CapacityError(Exception):
    """The write would displace pinned or more valuable memories."""


def _advance(db: sqlite3.Connection, key: int, stage: int) -> int:
    vector, cold, data, compressed = db.execute(
        """SELECT vector,cold,payload,compressed FROM memories LEFT JOIN media USING(id)
           WHERE id=?""",
        (key,),
    ).fetchone()
    saved = 0
    if stage >= 2 and not cold and vector:
        packed = codec.quantize(vector)
        saved += len(vector) - len(packed)
        vector = packed
    if data and (not compressed or stage == 3):
        raw = zlib.decompress(data) if compressed else data
        packed = zlib.compress(raw, level=(1 if stage == 1 else 9 if stage == 3 else 6))
        if len(packed) < len(data):
            db.execute("UPDATE media SET payload=?,compressed=1 WHERE id=?", (packed, key))
            saved += len(data) - len(packed)
    db.execute(
        "UPDATE memories SET stage=?,cold=?,vector=?,size=size-? WHERE id=?",
        (stage, stage >= 2, vector, saved, key),
    )
    return saved


def expire(
    db: sqlite3.Connection, policy: Policy, now: float, limit: int = -1
) -> tuple[int, int]:
    expired = db.execute(
        "DELETE FROM memories WHERE id IN (SELECT id FROM memories WHERE expires<=? LIMIT ?)",
        (now, limit),
    ).rowcount
    retired = db.execute(
        """DELETE FROM retired WHERE event_key IN
           (SELECT event_key FROM retired WHERE received<=? LIMIT ?)""",
        (now - policy.retry_window_s, max(0, limit - expired) if limit >= 0 else -1),
    ).rowcount
    return expired, retired


def maintain(
    db: sqlite3.Connection,
    policy: Policy,
    now: float,
    writing: int | None = None,
    *,
    max_rows: int | None = None,
    defer: bool = False,
) -> dict[str, int]:
    expired = retired = 0
    if writing is None:
        expired, retired = expire(db, policy, now, max_rows or -1)
    remaining = None if max_rows is None else max_rows - expired - retired
    saved = evicted = 0
    moved = [0] * 4
    # Visit the oldest target first to avoid multiple transitions in a single pass.
    for target, age in (
        (3, policy.archive_after_s),
        (2, policy.cold_after_s),
        (1, policy.warm_after_s),
    ):
        if defer or age is None:
            continue
        for prior in range(target):
            while remaining is None or remaining > 0:
                keys = db.execute(
                    "SELECT id FROM memories WHERE stage=? AND touched<=? ORDER BY touched,id LIMIT ?",
                    (prior, now - age, min(64, remaining or 64)),
                ).fetchall()
                for (key,) in keys:
                    saved += _advance(db, key, target)
                    moved[target] += 1
                if remaining is not None:
                    remaining -= len(keys)
                if len(keys) < 64:
                    break

    used = db.execute("SELECT used FROM config").fetchone()[0]
    # Pressure is always synchronous. A successful commit must respect the budget.
    while used > policy.budget_bytes:
        row = db.execute(
            "SELECT id FROM memories WHERE cold=0 ORDER BY touched,id LIMIT 1"
        ).fetchone()
        if not row:
            break
        gain = _advance(db, row[0], 2)
        used -= gain
        saved += gain
        moved[2] += 1

    if used > policy.budget_bytes:
        db.create_function("strength", 2, lambda base, t: policy.strength(base, t, now))
        while used > policy.budget_bytes:
            candidates = db.execute(
                """SELECT id,size FROM memories WHERE pinned=0
                   ORDER BY active, strength(base,touched), observed, id LIMIT 64"""
            ).fetchall()
            if not candidates:
                raise CapacityError(
                    "pinned memories exceed the budget; transaction rolled back"
                )
            for key, size in candidates:
                if key == writing:
                    raise CapacityError("new memory would be evicted; transaction rolled back")
                db.execute("DELETE FROM memories WHERE id=?", (key,))
                evicted += 1
                used -= size
                if used <= policy.budget_bytes:
                    break
    return {
        "expired": expired,
        "warmed": moved[1],
        "cooled": moved[2],
        "archived": moved[3],
        "saved_bytes": saved,
        "evicted": evicted,
    }
