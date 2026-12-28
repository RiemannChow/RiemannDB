"""Vector plans, batched scoring and connection-local HNSW snapshots."""

from __future__ import annotations

import hashlib
import heapq
import math
import sqlite3
import struct
import threading
from dataclasses import dataclass
from types import ModuleType
from typing import Any

from . import codec, intelligence
from .model import Point, Policy
from .retention import CapacityError

try:
    import riemanndb_native as _native
except ImportError:
    _native = None


def select_backend(name: str) -> ModuleType | None:
    if name not in ("auto", "python", "rust"):
        raise ValueError("backend must be auto, python or rust")
    if name == "python":
        return None
    if _native is None or not getattr(_native, "__version__", "").startswith(
        (
            "0.4.",
            "0.5.",
            "0.6.",
            "0.7.",
            "0.8.",
            "0.9.",
            "1.0.",
            "1.1.",
            "1.2.",
            "1.3.",
            "1.4.",
            "1.5.",
            "1.6.",
            "2.0.",
        )
    ):
        if name == "rust":
            raise RuntimeError("install riemanndb-native 2.0.x from ./native for Rust search")
        return None
    return _native


@dataclass(frozen=True)
class Index:
    graph: Any
    cutoff: int
    count: int
    reserved: int


def _reservation(count, dimensions, available):
    # Charge float32 data plus a link/allocator allowance, including a live old
    # graph during replacement. This is admission control, not a process RSS cap.
    reserved = count * (4 * dimensions + 1024)
    if available is not None and reserved > available:
        raise CapacityError(
            "graph exceeds index budget; drop unused indexes or use exact search"
        )
    return reserved


def _hash_rows(digest, batch):
    for key, blob in batch:
        digest.update(struct.pack("<QI", key, len(blob)))
        digest.update(blob)


def build(
    db: sqlite3.Connection,
    native: ModuleType | None,
    space: str,
    *,
    available: int | None,
    persist: bool = False,
    load: bool = False,
) -> Index:
    if not native:
        raise RuntimeError("HNSW requires the Rust backend")
    row = db.execute("SELECT dimensions FROM spaces WHERE name=?", (space,)).fetchone()
    if not row:
        raise ValueError(f"unknown embedding space: {space!r}")
    dim = row[0]
    if load:
        snapshot = db.execute(
            "SELECT cutoff,nodes,digest FROM graph_cache WHERE space=?", (space,)
        ).fetchone()
        if not snapshot:
            raise LookupError("no persisted vector index")
        cutoff, count, expected = snapshot
    else:
        cutoff, count = db.execute(
            "SELECT coalesce(max(id),0),count(*) FROM memories WHERE space=?", (space,)
        ).fetchone()
    reserved = _reservation(count, dim, available)
    graph = native.Hnsw(dim)
    digest = hashlib.sha256(
        b"RiemannDB HNSW v1" + struct.pack("<Iqq", dim, cutoff, count) + space.encode()
    )
    topology = hashlib.sha256()
    if persist:
        db.execute("DELETE FROM graph_cache WHERE space=?", (space,))
        db.execute("INSERT INTO graph_cache VALUES(?,?,?,?)", (space, cutoff, count, b""))
    rows = db.execute(
        "SELECT id,vector FROM memories NOT INDEXED WHERE space=? AND id<=? ORDER BY id",
        (space, cutoff),
    )
    chunks = None
    if load:
        chunks = db.execute(
            "SELECT seq,links FROM graph_chunks WHERE space=? ORDER BY seq", (space,)
        )
    # Avoid wrapping every vector in sqlite3.Row on drivers with cursor factories.
    tuples = hasattr(rows, "row_factory")
    if tuples:
        rows.row_factory = None
    offset = seq = 0
    while batch := rows.fetchmany(128):
        pairs = batch if tuples else [(r[0], r[1]) for r in batch]
        if load:
            if offset + len(batch) > count:
                raise ValueError("invalid vector index count")
            entry = chunks.fetchone()
            if not entry or entry[0] != seq:
                raise ValueError("incomplete vector index")
            links = entry[1]
            graph.restore_chunk(pairs, links)
            topology.update(links)
        else:
            graph.extend(pairs)
        if persist or load:
            _hash_rows(digest, pairs)
        offset += len(batch)
        seq += 1
    if persist:
        # Later insertions add reverse edges to earlier chunks. Only serialize
        # when all layers have reached their final topology.
        for seq, start in enumerate(range(0, count, 128)):
            links = bytes(graph.links(start, min(128, count - start)))
            db.execute("INSERT INTO graph_chunks VALUES(?,?,?)", (space, seq, links))
            topology.update(links)
    digest.update(topology.digest())
    if load:
        if chunks.fetchone() or offset != count or digest.digest() != expected:
            raise ValueError("stale or damaged vector index; rebuild it")
        graph.finish_restore()
    topology = hashlib.sha256()
    if persist:
        db.execute("UPDATE graph_cache SET digest=? WHERE space=?", (digest.digest(), space))
    return Index(graph, cutoff, count, reserved)


# Concurrent SQLite row decoding repeatedly releases and reacquires the GIL.
# Stripe only cold bounded imports. Each connection keeps its own snapshot.
_IMPORT_LOCKS = tuple(threading.RLock() for _ in range(64))


class ScanCache:
    """One immutable, bounded scan per connection. Never cache claim visibility."""

    def __init__(self):
        self.key = None
        self.buffer = None
        self.pending = None

    def get(self, db, native, space, dim, now, episode, clustered=False):
        key = (
            space,
            episode,
            dim,
            db.total_changes,
            db.execute("PRAGMA data_version").fetchone()[0],
        )
        if self.key == key and self.start <= now < self.deadline:
            return self.buffer
        target = key[:3]
        if self.pending != target:
            self.pending = target
            return None
        filename = db.execute("PRAGMA database_list").fetchone()[2]
        lock = _IMPORT_LOCKS[hash(filename or id(db)) % len(_IMPORT_LOCKS)]
        with lock:
            return self._load(db, native, space, dim, now, episode, clustered, key)

    def _load(self, db, native, space, dim, now, episode, clustered, key):
        self.buffer = None
        self.key = None
        self.start = now
        self.deadline = math.inf
        cap = min(16384, 8 * 1024 * 1024 // (4 * dim + 48))
        where = "space=?" if episode is None else "space=? AND episode=?"
        params = (space,) if episode is None else (space, episode)
        if db.execute(
            f"SELECT 1 FROM memories WHERE {where} LIMIT 1 OFFSET ?", (*params, cap)
        ).fetchone():
            self.key = key
            return None
        deadline, claims = db.execute(
            f"""SELECT min(CASE WHEN expires>? THEN expires END), max(modality='claim')
                FROM memories WHERE {where} AND active=1""",
            (now, *params),
        ).fetchone()
        if claims:
            self.key = key
            return None
        if deadline is not None:
            self.deadline = deadline
        cursor = db.execute(
            f"""SELECT id,observed,base,touched,vector FROM memories
                WHERE {where} AND active=1 AND (expires IS NULL OR expires>?) ORDER BY id""",
            (*params, now),
        )
        cursor.row_factory = None
        rows = cursor.fetchall()
        if clustered and hasattr(native.Scan, "ann_rank"):
            self.buffer = native.Scan(dim, rows, True)
        else:
            self.buffer = native.Scan(dim, rows)
        self.key = key
        return self.buffer


def score(strength: float, similarity: float | None) -> float:
    if similarity is None:
        return strength
    return 0.8 * (similarity + 1) / 2 + 0.2 * strength


def top_k(
    db: sqlite3.Connection,
    *,
    where: str,
    history: bool,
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
    ids_only: bool = False,
    scan=None,
    shortlist=False,
) -> list[tuple[sqlite3.Row, float | None]] | list[int]:
    """Rank lightweight rows, fetching descriptions and metadata only for the winners."""
    fields = "id,observed,base,touched"
    rank = getattr(native, "rank_batch", None) if query else None
    if query:
        fields += ",vector" if rank else ",vector,cold"
    if near is not None:
        fields += ",x,y,z"
    sql = f"SELECT {fields} FROM memories"

    def candidates(rows):
        while batch := rows.fetchmany(128):
            if near is not None:
                batch = [
                    r for r in batch if math.dist(near, (r["x"], r["y"], r["z"])) <= radius
                ]
            if not batch:
                continue
            if rank:
                yield from rank(query, [r[:5] for r in batch], now, policy.half_life_s, limit)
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
    if scan is None and index and index.count > ef_search and limit <= ef_search:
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
    if scan is not None:
        args_rank = (query, now, policy.half_life_s, min(limit, 16384))
        if (
            shortlist
            and index
            and index.count > ef_search
            and limit <= ef_search
            and hasattr(native, "SCAN_SHORTLIST")
        ):
            if hasattr(scan, "ann_rank"):
                best = scan.ann_rank(
                    index.graph,
                    query,
                    1.0,
                    now,
                    policy.half_life_s,
                    limit,
                    ef_search,
                    index.cutoff,
                )
            else:
                best = scan.rank(
                    *args_rank, (index.graph.candidates(query, ef_search), index.cutoff)
                )
        else:
            best = scan.rank(*args_rank)
    elif len(best) < limit:
        # Narrow filters, expiration or deletion may exhaust an ANN shortlist.
        rows = db.execute(f"{sql} WHERE {where}", args)
        best = heapq.nlargest(limit, candidates(rows))
    if ids_only:
        return [entry[2] for entry in best]
    result = []
    for start in range(0, len(best), 256):
        chunk = best[start : start + 256]
        marks = ",".join("?" for _ in chunk)
        # Default search already checked the entire chain in this snapshot.
        current = intelligence.CURRENT if history else "1"
        params = [now, now, now] if history else []
        rows = db.execute(
            f"""SELECT id,text,modality,observed,x,y,z,frame,episode,metadata,fact,
                confidence,importance,pinned,hits,space,cold,size,stage,source,base,touched,
                {current} AS is_current FROM memories WHERE id IN ({marks})""",
            [*params, *(entry[2] for entry in chunk)],
        )
        by_id = {r["id"]: r for r in rows}
        result.extend((by_id[key], similarity) for _, _, key, similarity in chunk)
    return result
