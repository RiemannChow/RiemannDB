"""Vector plans, batched scoring and connection-local HNSW snapshots."""

from __future__ import annotations

import heapq
import math
import sqlite3
from dataclasses import dataclass
from types import ModuleType
from typing import Any

from . import codec
from .model import Point, Policy

try:
    import riemanndb_native as _native
except ImportError:
    _native = None


def select_backend(name: str) -> ModuleType | None:
    if name not in ("auto", "python", "rust"):
        raise ValueError("backend must be auto, python or rust")
    if name == "python":
        return None
    if _native is None or not getattr(_native, "__version__", "").startswith("0.3."):
        if name == "rust":
            raise RuntimeError("install riemanndb-native 0.3.x from ./native for Rust search")
        return None
    return _native


@dataclass(frozen=True)
class Index:
    graph: Any
    cutoff: int
    count: int


def build(db: sqlite3.Connection, native: ModuleType | None, space: str) -> Index:
    if not native:
        raise RuntimeError("HNSW requires the Rust backend")
    row = db.execute("SELECT dimensions FROM spaces WHERE name=?", (space,)).fetchone()
    if not row:
        raise ValueError(f"unknown embedding space: {space!r}")
    graph = native.Hnsw(row[0])
    rows = db.execute("SELECT id,vector FROM memories WHERE space=? ORDER BY id", (space,))
    count = cutoff = 0
    while batch := rows.fetchmany(128):
        graph.extend([(r[0], r[1]) for r in batch])
        cutoff = batch[-1][0]
        count += len(batch)
    return Index(graph, cutoff, count)


def score(strength: float, similarity: float | None) -> float:
    if similarity is None:
        return strength
    return 0.8 * (similarity + 1) / 2 + 0.2 * strength


def top_k(
    db: sqlite3.Connection,
    *,
    where: str,
    args: list,
    near: Point | None,
    radius: float | None,
    query: tuple[float, ...] | None,
    policy: Policy,
    now: float,
    limit: int,
    native: ModuleType | None,
    index: Index | None,
    ef_search: int,
) -> list[tuple[sqlite3.Row, float | None]]:
    """Rank lightweight rows, fetching descriptions and metadata only for the winners."""
    fields = "id,observed,base,touched"
    if near is not None:
        fields += ",x,y,z"
    if query:
        fields += ",vector,cold"
    sql = f"SELECT {fields} FROM memories"

    def candidates(rows):
        while batch := rows.fetchmany(128):
            if near is not None:
                batch = [
                    r for r in batch if math.dist(near, (r["x"], r["y"], r["z"])) <= radius
                ]
            if not batch:
                continue
            if query and native:
                similarities = native.cosines(query, [r["vector"] for r in batch])
            elif query:
                similarities = [codec.cosine(query, r["vector"], r["cold"]) for r in batch]
            else:
                similarities = [None] * len(batch)
            for row, similarity in zip(batch, similarities):
                strength = policy.strength(row["base"], row["touched"], now)
                yield score(strength, similarity), row["observed"], row["id"], similarity

    best = []
    if index and index.count > ef_search and limit <= ef_search:
        # AUTOINCREMENT means later inserts have strictly larger IDs. Recheck
        # all predicates on the graph candidates AND score every newer row.
        ids = index.graph.candidates(query, ef_search)
        marks = ",".join("?" for _ in ids)
        plan = (
            f"{sql} NOT INDEXED WHERE id IN ({marks}) AND {where}"
            f" UNION ALL {sql} NOT INDEXED WHERE id>? AND {where}"
        )
        rows = db.execute(plan, [*ids, *args, index.cutoff, *args])
        best = heapq.nlargest(limit, candidates(rows))
    if len(best) < limit:
        # Narrow filters, expiration or deletion may exhaust an ANN shortlist.
        rows = db.execute(f"{sql} WHERE {where}", args)
        best = heapq.nlargest(limit, candidates(rows))
    result = []
    for start in range(0, len(best), 256):
        chunk = best[start : start + 256]
        marks = ",".join("?" for _ in chunk)
        rows = db.execute(
            f"SELECT * FROM memories WHERE id IN ({marks})", [entry[2] for entry in chunk]
        )
        by_id = {r["id"]: r for r in rows}
        result.extend((by_id[key], similarity) for _, _, key, similarity in chunk)
    return result
