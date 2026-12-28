"""Transactional writer and retrieval API. All operations stay on the device."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from collections.abc import Callable, Iterable
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import (
    codec,
    episodes,
    events,
    governance,
    intelligence,
    recovery,
    retention,
    retrieval,
    schema,
    security,
    storage,
    sync,
    transfer,
)
from . import metrics as telemetry
from .model import Memory, Point, Policy, finite, priority, unit
from .resources import MaintenanceWorker, ResourceLimits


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
        limits: ResourceLimits | None = None,
        key: bytes | None = None,
        read_only: bool = False,
        auto_migrate: bool = True,
        clock: Callable[[], float] = time.time,
    ):
        if type(auto_migrate) is not bool:
            raise TypeError("auto_migrate must be a bool")
        self._native = retrieval.select_backend(backend)
        self._scan = retrieval.ScanCache()
        self._timings: dict[str, telemetry.Timing] = {}
        self._indexes: dict[str, retrieval.Index] = {}
        self._worker: MaintenanceWorker | None = None
        self.limits = limits or ResourceLimits()
        self._retry_cursor = b""
        self._page_limit = self.limits.database_bytes
        self._clock = clock
        self._key = key
        self._read_only = read_only
        self._db = security.connect(path, key=key, read_only=read_only)
        try:
            self.limits.apply(self._db)
            self._local_pages = self._db.execute("PRAGMA max_page_count").fetchone()[0]
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA synchronous=EXTRA")
            self._db.execute("PRAGMA fullfsync=ON")
            with self._transaction(write=not read_only):
                version = self._db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0 and not read_only:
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
                if not read_only and (version == 0 or auto_migrate):
                    schema.migrate(self._db)
                schema.verify_format(self._db)
                if not read_only:
                    retention.compact_guards(self._db, self._page_limit is not None)
                    schema.install_tracking(self._db)
                saved = self._db.execute("SELECT policy FROM config").fetchone()[0]
                self.policy = Policy(**json.loads(saved))
                if policy is not None and self.policy != policy:
                    raise ValueError("policy differs from the stored database policy")
        except BaseException:
            self.close()
            raise

    @classmethod
    def open_profile(
        cls, root, profile: str, *, key: bytes, read_only: bool = False, **options
    ):
        """Open one independently keyed file per caller-selected profile."""
        security.raw_key(key)
        path = security.profile_path(root, _name(profile, "profile"), read_only=read_only)
        return cls(path, key=key, read_only=read_only, **options)

    def _require_writer(self):
        if self._read_only:
            raise PermissionError("this database is read-only")

    @contextmanager
    def _transaction(self, write: bool = True, *, admit=False):
        if write:
            self._require_writer()
        db = self._db
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            if write:
                # Refresh after acquiring the writer lock, including connections
                # opened before another writer changed the shared policy.
                limit, reserve = storage.policy(db, self.limits.database_bytes)
                if limit != self._page_limit:
                    if limit is None:
                        db.execute(f"PRAGMA max_page_count={self._local_pages}")
                    else:
                        ResourceLimits(database_bytes=limit).apply(db)
                    self._page_limit = limit
            yield db
            if write and admit:
                storage.check_reserve(db, limit, reserve)
            db.commit()
        except BaseException as exc:
            db.rollback()
            if (
                write
                and self._page_limit is not None
                and (
                    getattr(exc, "sqlite_errorcode", None) == 13
                    or str(exc) == "database or disk is full"
                )
            ):
                raise retention.StorageFull(
                    "database or disk is full; check page headroom and free space"
                ) from exc
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self) -> None:
        try:
            self.stop_maintenance()
        finally:
            self._indexes.clear()
            self._scan = retrieval.ScanCache()
            self._key = None
            self._db.close()

    @property
    def replica_id(self) -> str:
        """Feed identity. Backup and upgrade preserve it, restore starts a new feed."""
        return self._db.execute("SELECT replica FROM config").fetchone()[0]

    @telemetry.measured
    def publish(self, keys: Iterable[int]) -> int:
        """Share local IDs in dependency order. Return the number newly enrolled."""
        with self._transaction(admit=True) as db:
            return sync.publish(db, keys, finite(self._clock(), "clock"))

    def sync_cursor(self, peer: str) -> int:
        """Last durably applied sequence number for this peer, initially zero."""
        return sync.cursor(self._db, peer)

    @telemetry.measured
    def retire_peer(self, peer: str) -> int:
        """Permanently reject this peer and purge its imports and dependent claims."""
        with self._transaction() as db:
            count = sync.retire(db, peer)
        if count:
            self._indexes.clear()
            self._scan = retrieval.ScanCache()
        return count

    @telemetry.measured
    def export_changes(
        self, *, after: int, secret: bytes, limit: int = 64, max_bytes: int = sync.MAX_PACKET
    ) -> bytes | None:
        """Emit an authenticated plaintext packet, or None when caught up."""
        with self._transaction(write=False) as db:
            return sync.export(
                db,
                self.replica_id,
                finite(self._clock(), "clock"),
                after,
                limit,
                secret,
                max_bytes,
            )

    @telemetry.measured
    def apply_changes(self, packet: bytes, *, peer: str, secret: bytes) -> sync.SyncResult:
        """Verify and apply a trusted peer's packet and cursor in one transaction."""
        with self._transaction() as db:
            result = sync.apply(self, db, packet, peer, secret)
        if result.removed:
            self._indexes.clear()
            self._scan = retrieval.ScanCache()
        return result

    def feed_state(self) -> dict:
        """Exchange with an authenticated peer before choosing the next range."""
        with self._transaction(write=False) as db:
            parent, generation = (None, 0)
            if governance.exists(db, "lineage"):
                parent, generation = db.execute(
                    "SELECT parent,generation FROM lineage"
                ).fetchone()
            high = db.execute(
                "SELECT coalesce(max(seq),0) FROM sqlite_sequence WHERE name='outbox'"
            ).fetchone()[0]
            return {
                "peer": self.replica_id,
                "parent": parent,
                "generation": generation,
                "high": high,
                "floor": governance.floor(db),
            }

    def sync_plan(self, state: dict) -> dict:
        """Read-only comparison. Never authorize or retire a peer based on a report."""
        with self._transaction(write=False) as db:
            peer = state["peer"]
            progress = sync.cursor(db, peer)
            high = sync._integer(state["high"], 0)
            floor = sync._integer(state["floor"], 0, high)
            parent = state["parent"]
            if peer == self.replica_id or sync._retired(db, peer):
                action = "reject"
            elif parent and sync.cursor(db, parent) and not sync._retired(db, parent):
                action = "reconcile"
            elif progress > high or (
                0 < progress < floor and not governance.covered(db, peer, floor)
            ):
                action = "reseed"
            else:
                action = "pull" if progress < high else "current"
            return {"action": action, "after": progress, "through": high}

    def stream_chunks(
        self,
        *,
        after: int,
        secret: bytes,
        encryption_key: bytes | None = None,
        chunk_bytes: int = 256 * 1024,
        max_bytes: int = transfer.DEFAULT_LIMIT,
    ):
        """Stream a validated entry. Drain into a FrameStore before network I/O."""
        with self._transaction(write=False) as db:
            frames = transfer.export(
                db,
                self.replica_id,
                finite(self._clock(), "clock"),
                after,
                secret,
                encryption_key,
                chunk_bytes,
                max_bytes,
                streaming=True,
            )
            if frames:
                yield from frames

    def export_chunks(
        self,
        *,
        after: int,
        secret: bytes,
        encryption_key: bytes | None = None,
        chunk_bytes: int = 256 * 1024,
        max_bytes: int = transfer.DEFAULT_LIMIT,
    ):
        """Snapshot one feed entry, then stream authenticated frames outside the lock."""
        with self._transaction(write=False) as db:
            return transfer.export(
                db,
                self.replica_id,
                finite(self._clock(), "clock"),
                after,
                secret,
                encryption_key,
                chunk_bytes,
                max_bytes,
            )

    @telemetry.measured
    def apply_chunks(
        self,
        chunks: Iterable[bytes],
        *,
        peer: str,
        secret: bytes,
        encryption_key: bytes | None = None,
        max_bytes: int = transfer.DEFAULT_LIMIT,
    ) -> sync.SyncResult:
        """Authenticate and assemble one complete entry before taking the writer lock."""
        self._require_writer()
        with (
            transfer.receive(
                chunks,
                peer,
                secret,
                encryption_key,
                max_bytes,
                memory=(self._key is not None and encryption_key is None)
                or not self._db.execute("PRAGMA database_list").fetchone()[2],
            ) as (after, entries, low, payload),
            self._transaction() as db,
        ):
            result = sync.apply_entries(self, db, peer, after, entries, low, binary=payload)
        if result.removed:
            self._indexes.clear()
            self._scan = retrieval.ScanCache()
        return result

    def start_maintenance(self, *, interval_s: float = 60, batch_size: int = 64) -> None:
        """Offload age-based transitions to a dedicated file connection."""
        self._require_writer()
        if self._worker is not None:
            raise RuntimeError("maintenance already started")
        path = self._db.execute("PRAGMA database_list").fetchone()[2]
        if not path:
            raise ValueError("background maintenance requires a file-backed database")
        self._worker = MaintenanceWorker(
            lambda: MemoryDB(
                path, clock=self._clock, limits=self.limits, backend="python", key=self._key
            ),
            interval_s,
            batch_size,
        )

    def stop_maintenance(self) -> None:
        """Wait for any active batch and propagate background errors."""
        if self._worker:
            worker, self._worker = self._worker, None
            worker.stop()

    def set_storage_budget(self, database_bytes: int | None, *, reserve_bytes: int = 0) -> None:
        """Persist a shared main-file cap. None removes only the shared policy."""
        with self._transaction() as db:
            storage.configure(db, database_bytes, reserve_bytes)

    def acknowledge(self, receiver: str, cursor: int) -> None:
        """Register each receiver at zero. Advance only from its durable cursor."""
        with self._transaction() as db:
            governance.acknowledge(db, receiver, cursor)

    def retire_receiver(self, receiver: str) -> None:
        """Permanently remove a downstream receiver from collection decisions."""
        with self._transaction() as db:
            governance.retire(db, receiver)

    def storage_forecast(self, previous: dict | None = None) -> dict:
        with self._transaction(write=False) as db:
            return governance.forecast(
                db, finite(self._clock(), "clock"), self.limits.database_bytes, previous
            )

    def govern_storage(self, *, batch: int = 128) -> dict:
        """Double the bounded maintenance pass under physical page pressure."""
        sync._integer(batch, 1, 5000)
        with self._transaction() as db:
            now = finite(self._clock(), "clock")
            sample = governance.forecast(db, now, self.limits.database_bytes, None)
            limit = batch * 2 if sample["pressure"] else batch
            removed = governance.collect(db, limit)
            expired, retries = retention.expire(db, self.policy, now, limit)
            return {
                "withdrawals": removed,
                "expired": expired,
                "retries": retries,
                "batch": limit,
            }

    def storage_report(self) -> dict:
        """Account for all pages including indexes, guards and withdrawal metadata."""
        with self._transaction(write=False) as db:
            limit, reserve = storage.policy(db, self.limits.database_bytes)
            return {
                **telemetry.gauges(db, finite(self._clock(), "clock"), limit),
                "maintenance_reserve_bytes": reserve,
                "occupied_by_category": storage.breakdown(db),
            }

    def metrics(self) -> dict:
        """Take a content-free snapshot. Counters cover this connection's lifetime."""
        with self._transaction(write=False) as db:
            stats = self.stats()
            limit, reserve = storage.policy(db, self.limits.database_bytes)
            values = telemetry.gauges(db, finite(self._clock(), "clock"), limit)
            values["maintenance_reserve_bytes"] = reserve
            values.update({k: stats[k] for k in ("records", "used_bytes", "budget_bytes")})
            values["budget_ratio"] = stats["used_bytes"] / stats["budget_bytes"]
            values["index_reserved_bytes"] = sum(i.reserved for i in self._indexes.values())
            values["maintenance_running"] = int(
                self._worker is not None and not self._worker.failed
            )
            values["maintenance_failed"] = int(self._worker is not None and self._worker.failed)
            values["maintenance_passes"] = self._worker.passes if self._worker else 0
            return {
                "gauges": values,
                "operations": {
                    name: sample.snapshot() for name, sample in self._timings.items()
                },
            }

    def prometheus(self) -> str:
        """Render metrics as Prometheus text. No listener or background export."""
        return telemetry.prometheus(self.metrics())

    def resource_usage(self) -> dict:
        """Report per-connection targets, graph reservations and physical page usage."""
        if self._worker:
            self._worker.check()
        with self._transaction(write=False) as db:
            page = int(db.execute("PRAGMA page_size").fetchone()[0])
            cache = db.execute("PRAGMA cache_size").fetchone()[0]
            budget, _ = storage.policy(db, self.limits.database_bytes)
            tiers = dict.fromkeys(retention.TIERS, 0)
            for stage, count in db.execute(
                "SELECT stage,count(*) FROM memories GROUP BY stage"
            ):
                tiers[retention.TIERS[stage]] = count
            return {
                "tiers": tiers,
                "page_bytes": page * db.execute("PRAGMA page_count").fetchone()[0],
                "database_limit_bytes": (
                    page * min(budget // page, 4294967294)
                    if budget
                    else page * self._local_pages
                ),
                "cache_target_bytes": cache * page if cache >= 0 else -cache * 1024,
                "index_reserved_bytes": sum(i.reserved for i in self._indexes.values()),
                "index_limit_bytes": self.limits.index_bytes,
                "maintenance_passes": self._worker.passes if self._worker else None,
            }

    @property
    def backend(self) -> str:
        """The active exact-scoring backend."""
        return "rust" if self._native else "python"

    @telemetry.measured
    def extend_vector_index(self, space: str = "default", *, batch: int = 128) -> int:
        """Append at most batch rows to a live HNSW graph. Persisted snapshots stay immutable."""
        sync._integer(batch, 1, 4096)
        index = self._indexes.get(space)
        if index is None:
            raise RuntimeError("build or load a vector index first")
        with self._transaction(write=False) as db:
            dimensions = db.execute(
                "SELECT dimensions FROM spaces WHERE name=?", (space,)
            ).fetchone()[0]
            available = self.limits.index_bytes
            if available is not None:
                available -= sum(i.reserved for i in self._indexes.values())
            rows = db.execute(
                """SELECT id,vector,cold FROM memories WHERE space=? AND id>?
                ORDER BY id LIMIT ?""",
                (space, index.cutoff, batch),
            ).fetchall()
            if not rows:
                return 0
            growth = retrieval._reservation(len(rows), dimensions, available)
            for key, blob, cold in rows:
                recovery.checked_vector(key, blob, cold, dimensions)
            try:
                index.graph.extend([(key, blob) for key, blob, _ in rows])
            except BaseException:
                # Native extension may have consumed a prefix on failure.
                self._indexes.pop(space, None)
                raise
            self._indexes[space] = retrieval.Index(
                index.graph, rows[-1][0], index.count + len(rows), index.reserved + growth
            )
            return len(rows)

    def _prepare_index(self, space, *, persist=False, load=False):
        available = self.limits.index_bytes
        if available is not None:
            available -= sum(i.reserved for i in self._indexes.values())
        with self._transaction(write=persist, admit=persist) as db:
            index = retrieval.build(
                db,
                self._native,
                _name(space, "space"),
                available=available,
                persist=persist,
                load=load,
            )
        self._indexes[space] = index
        return index.count

    @telemetry.measured
    def build_vector_index(self, space: str = "default", *, persist: bool = False) -> int:
        """Build HNSW and optionally store the topology in the same database."""
        return self._prepare_index(space, persist=persist)

    @telemetry.measured
    def load_vector_index(self, space: str = "default") -> int:
        """Verify and restore topology. Rebuild after deletion or vector changes."""
        return self._prepare_index(space, load=True)

    def drop_vector_index(self, space: str = "default", *, persistent: bool = False) -> bool:
        """Release this connection's graph. Optionally also remove the saved cache."""
        removed = False
        if persistent:
            with self._transaction() as db:
                removed = bool(
                    db.execute("DELETE FROM graph_cache WHERE space=?", (space,)).rowcount
                )
        return self._indexes.pop(space, None) is not None or removed

    def _dimensions(self, space: str, length: int, *, create: bool):
        _name(space, "space")
        row = self._db.execute(
            "SELECT dimensions FROM spaces WHERE name=?", (space,)
        ).fetchone()
        if not row and create:
            self._db.execute("INSERT INTO spaces VALUES (?,?)", (space, length))
        elif row and row[0] != length:
            raise ValueError(f"{space!r} expects {row[0]} dimensions, got {length}")

    @telemetry.measured
    def replay_episode(
        self, episode: str, *, after: tuple[float, int] | None = None, limit: int = 100
    ) -> list[Memory]:
        """Chronological retained history. Page by the last (observed_at, id) pair."""
        sync._integer(limit, 1, 4096)
        with self._transaction(write=False) as db:
            return episodes.replay(
                self,
                db,
                _name(episode, "episode"),
                finite(self._clock(), "clock"),
                after,
                limit,
            )

    @telemetry.measured
    def associated(self, key: int, *, window_s: float = 1, limit: int = 10) -> list[Memory]:
        """Nearest valid records of other modalities within the same episode."""
        sync._integer(key)
        sync._integer(limit, 1, 4096)
        window = finite(window_s, "window_s")
        if window < 0:
            raise ValueError("negative time window")
        with self._transaction(write=False) as db:
            return episodes.associate(
                self, db, key, finite(self._clock(), "clock"), window, limit
            )

    @telemetry.measured
    def consolidate(
        self,
        episode: str,
        subject: str,
        property: str,
        *,
        min_sources: int = 2,
        valid_for_s: float | None = None,
    ) -> int | None:
        """Record a consensus claim from each source's latest labeled observation."""
        sync._integer(min_sources, 1, 512)
        if valid_for_s is not None:
            valid_for_s = finite(valid_for_s, "valid_for_s")
            if valid_for_s <= 0:
                raise ValueError("valid_for_s must be positive")
        with self._transaction(admit=True) as db:
            return episodes.consolidate(
                self,
                db,
                _name(episode, "episode"),
                _name(subject, "subject"),
                _name(property, "property"),
                self._before_write(db),
                min_sources,
                valid_for_s,
            )

    @telemetry.measured
    def manage_episode(self, episode: str, action: str) -> int:
        """Pin, release or archive local records. Purge cascades to dependent claims."""
        with self._transaction() as db:
            count = episodes.manage(
                db,
                self.policy,
                _name(episode, "episode"),
                action,
                finite(self._clock(), "clock"),
            )
        if count and action == "purge":
            self._indexes.clear()
            self._scan = retrieval.ScanCache()
        return count

    def set_source_trust(self, source: str, trust: float) -> None:
        """Persist a source weight. A change applies to existing evidence on next read."""
        with self._transaction() as db:
            db.execute(
                """INSERT INTO source_trust VALUES(?,?) ON CONFLICT(source)
                DO UPDATE SET trust=excluded.trust""",
                (_name(source, "source"), unit(trust, "trust")),
            )

    @telemetry.measured
    def claim(
        self,
        subject: str,
        property: str,
        value: str,
        *,
        source: str,
        confidence: float,
        observed_at: float | None = None,
        valid_for_s: float | None = None,
        evidence: Iterable[int] = (),
        event_id: str | None = None,
        importance: float = 0.5,
        pinned: bool = False,
    ) -> int:
        """Record a structured assertion and link it to prior local evidence."""
        subject = _name(subject, "subject")
        attribute = _name(property, "property")
        value = _name(value, "value")
        if valid_for_s is not None:
            valid_for_s = finite(valid_for_s, "valid_for_s")
            if valid_for_s <= 0:
                raise ValueError("valid_for_s must be positive")
        parents = tuple(evidence)
        if any(type(i) is not int or not 0 < i < 2**63 for i in parents):
            raise ValueError("evidence must contain positive observation IDs")
        parents = tuple(sorted(set(parents)))
        with self._transaction(admit=True) as db:
            now = self._before_write(db)
            if observed_at is not None and finite(observed_at, "observed_at") > now:
                raise ValueError("a claim cannot be observed in the future")
            return self._insert(
                db,
                now,
                (subject, attribute, value, valid_for_s, parents),
                None,
                value,
                source=source,
                confidence=confidence,
                observed_at=observed_at,
                importance=importance,
                pinned=pinned,
                event_id=event_id,
                modality="claim",
            )

    @telemetry.measured
    def trace(self, key: int) -> tuple[intelligence.Evidence, ...]:
        """Read the complete evidence DAG in ID order. Missing links raise KeyError."""
        with self._transaction(write=False) as db:
            return intelligence.trace(db, key, finite(self._clock(), "clock"))

    @telemetry.measured
    def recall(
        self,
        subject: str,
        property: str,
        *,
        min_confidence: float = 0.6,
        conflict_margin: float = 0.1,
        half_life_s: float | None = None,
        include_evidence: bool = False,
    ) -> intelligence.Recall:
        """Resolve live claims without reinforcing observations or changing stored heads."""
        half_life = (
            self.policy.half_life_s
            if half_life_s is None
            else finite(half_life_s, "half_life_s")
        )
        if not isinstance(include_evidence, bool):
            raise TypeError("include_evidence must be a bool")
        if half_life <= 0:
            raise ValueError("half_life_s must be positive")
        with self._transaction(write=False) as db:
            return intelligence.resolve(
                db,
                _name(subject, "subject"),
                _name(property, "property"),
                finite(self._clock(), "clock"),
                unit(min_confidence, "min_confidence"),
                unit(conflict_margin, "conflict_margin"),
                half_life,
                include_evidence,
            )

    @telemetry.measured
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
        with self._transaction(admit=True) as db:
            now = self._before_write(db)
            return self._insert(
                db,
                now,
                None,
                None,
                text=text,
                modality=modality,
                payload=payload,
                metadata=metadata,
                episode=episode,
                vector=vector,
                space=space,
                observed_at=observed_at,
                position=position,
                frame=frame,
                fact=fact,
                confidence=confidence,
                importance=importance,
                pinned=pinned,
                source=source,
                event_id=event_id,
            )

    def _before_write(self, db):
        if self._worker:
            self._worker.check()
        now = finite(self._clock(), "clock")
        self._retry_cursor = retention.before_write(
            db, self.policy, now, self._page_limit is not None, self._retry_cursor
        )
        return now

    @telemetry.measured
    def remember_many(self, observations: Iterable[dict]) -> list[int]:
        """Commit a batch with a common ingestion time or roll back every write."""
        with self._transaction(admit=True) as db:
            now = self._before_write(db)
            bulk = self._bulk_vectors(db, now, observations)
            if bulk is not None:
                return bulk
            keys = [
                self._insert(db, now, None, None, **observation) for observation in observations
            ]
            for start in range(0, len(keys), 500):
                chunk = set(keys[start : start + 500])
                marks = ",".join("?" for _ in chunk)
                if db.execute(
                    f"SELECT count(*) FROM memories WHERE id IN ({marks})", tuple(chunk)
                ).fetchone()[0] != len(chunk):
                    raise retention.CapacityError("batch displaced an earlier observation")
            return keys

    def _bulk_vectors(self, db, now, batch):
        """Batch plain caption/vector writes only when no eviction can be needed."""
        if type(batch) not in (list, tuple) or not 2 <= len(batch) <= 4096:
            return None
        if any(
            age == 0
            for age in (
                self.policy.warm_after_s,
                self.policy.archive_after_s,
            )
        ):
            return None
        if not all(
            type(item) is dict
            and {"text", "vector"} <= item.keys() <= {"text", "episode", "vector"}
            and type(item["vector"]) in (list, tuple)
            for item in batch
        ):
            return None
        cold = self.policy.cold_after_s == 0 and self._worker is None
        dim = len(batch[0]["vector"])
        if not 1 <= dim <= 16384 or len(batch) * dim > 2_000_000:
            return None
        base = priority(0.5, 1, 0)
        expiry = self.policy.expiry(base, now, False)
        rows = []
        sizes = []
        for item in batch:
            text = _name(item["text"], "text")
            episode = item.get("episode")
            if episode is not None:
                _name(episode, "episode")
            if len(item["vector"]) != dim:
                return None
            sizes.append(
                128
                + len(text.encode())
                + len((episode or "").encode())
                + len(b"textmap{}default")
                + dim * 4
            )
        if (
            db.execute("SELECT used FROM config").fetchone()[0] + sum(sizes)
            > self.policy.budget_bytes
        ):
            return None
        self._dimensions("default", dim, create=True)
        pack = getattr(self._native, "pack_batch", None)
        if pack:
            vectors = [tuple(map(float, item["vector"])) for item in batch]
            blobs = pack(vectors, [math.hypot(*v) for v in vectors])
        else:
            blobs = [codec.pack(codec.normalize(item["vector"])) for item in batch]
        for item, size, blob in zip(batch, sizes, blobs):
            if cold:
                blob = codec.quantize(blob)
                size -= 3 * dim
            rows.append(
                (
                    item["text"],
                    now,
                    item.get("episode"),
                    now,
                    base,
                    expiry,
                    blob,
                    size,
                    cold,
                    2 if cold else 0,
                )
            )
        prev = db.execute("SELECT coalesce(max(id),0) FROM memories").fetchone()[0]
        db.executemany(
            """INSERT INTO memories
            (text,modality,observed,frame,episode,metadata,active,confidence,importance,pinned,touched,base,expires,space,vector,size,source,cold,stage)
            VALUES (?,'text',?,'map',?,'{}',1,1,0.5,0,?,?,?,'default',?,?,'default',?,?)""",
            rows,
        )
        keys = [
            r[0] for r in db.execute("SELECT id FROM memories WHERE id>? ORDER BY id", (prev,))
        ]
        if len(keys) != len(rows):
            raise RuntimeError("unexpected batch size")
        # FTS5 flushes pending rows at statement boundaries. Insert whole
        # blocks while remaining below SQLite's legacy parameter limit.
        for offset in range(0, len(keys), 400):
            group = keys[offset : offset + 400]
            marks = ",".join(["(?,?)"] * len(group))
            words = []
            checks = []
            for key, row in zip(group, rows[offset : offset + 400]):
                words.extend((key, codec.tokens(row[0])))
                checks.extend((key, codec.content_digest("{}", row[6])))
            db.execute(f"INSERT INTO words(rowid,body) VALUES {marks}", words)
            db.execute(f"INSERT INTO content_checks VALUES {marks}", checks)
        retention.maintain(
            db, self.policy, now, writing=keys[-1], defer=self._worker is not None
        )
        return keys

    def _insert(
        self,
        db,
        now,
        assertion,
        origin,
        /,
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
        staged = origin is not None and isinstance(payload, transfer.Payload)
        if (not staged and not isinstance(payload, bytes)) or not isinstance(pinned, bool):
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
        if source != "default":
            size += len(source.encode())
        if assertion is not None:
            size += (
                48 + sum(len(part.encode()) for part in assertion[:3]) + 8 * len(assertion[4])
            )
        base = priority(importance, confidence, 0)
        if observed_at is not None:
            observed_at = finite(observed_at, "observed_at")
        checksum = (
            (payload.digest if staged else hashlib.sha256(payload).digest())
            if payload
            else None
        )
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
            if assertion is not None:
                fingerprint = events.digest((fingerprint.hex(), assertion))
            size += 64

        if event_key is not None:
            existing = events.lookup(
                db, event_key, fingerprint, now - self.policy.retry_window_s
            )
            if existing is not None:
                return existing
        observed = now if observed_at is None else observed_at
        expires = self.policy.expiry(base, now, pinned)
        if embedding:
            self._dimensions(space, len(embedding), create=True)
        active = fact is None or events.choose_head(db, fact, observed, confidence, origin)
        cursor = db.execute(
            """INSERT INTO memories
            (text,modality,observed,x,y,z,frame,episode,metadata,fact,active,confidence,
             importance,pinned,touched,base,expires,space,vector,size,digest,event_key,fingerprint,received,source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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
                source,
            ),
        )
        key = cursor.lastrowid
        if fact is not None:
            db.execute(
                "INSERT INTO fact_versions VALUES(?,?,?)",
                (key, events.digest(("fact", fact)), observed),
            )
        if origin:
            db.execute("INSERT INTO origins VALUES(?,?,?)", (key, *origin))
        db.execute("INSERT INTO words(rowid,body) VALUES(?,?)", (key, codec.tokens(text)))
        if blob or meta != "{}":
            db.execute(
                "INSERT INTO content_checks VALUES(?,?)",
                (key, codec.content_digest(meta, blob)),
            )
        if staged and payload:
            payload.save(db, key)
        elif payload:
            db.execute("INSERT INTO media(id,payload) VALUES(?,?)", (key, payload))
        retention.maintain(db, self.policy, now, writing=key, defer=self._worker is not None)
        if assertion is not None:
            intelligence.record(db, key, assertion, source, observed, confidence, now)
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
            metadata={} if row["metadata"] == "{}" else json.loads(row["metadata"]),
            fact=row["fact"],
            current=bool(row["is_current"]),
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
            tier=retention.TIERS[row["stage"]],
            source=row["source"],
        )

    @telemetry.measured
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
        reinforce: bool | None = None,
        approximate: bool = False,
        ef_search: int = 512,
    ) -> list[Memory]:
        """Intersect filters and return top hits. Time and Euclidean radius are inclusive."""
        return self._search(
            text,
            vector=vector,
            space=space,
            near=near,
            radius=radius,
            frame=frame,
            since=since,
            until=until,
            fact=fact,
            modality=modality,
            episode=episode,
            history=history,
            limit=limit,
            reinforce=reinforce,
            approximate=approximate,
            ef_search=ef_search,
            ids_only=False,
        )

    @telemetry.measured
    def search_ids(
        self, text: str | None = None, *, ef_search: int = 32, **filters
    ) -> list[int]:
        """Rank without hydration or reinforcement. Pass approximate=True to use HNSW."""
        return self._search(
            text, reinforce=False, ids_only=True, ef_search=ef_search, **filters
        )

    def _search(
        self,
        text: str | None = None,
        *,
        ids_only: bool,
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
        reinforce: bool | None = None,
        approximate: bool = False,
        ef_search: int = 512,
    ) -> list[Memory] | list[int]:
        """Intersect filters and return top hits. Time and Euclidean radius are inclusive."""
        if reinforce is None:
            reinforce = not self._read_only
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

        # A warm immutable scan already includes dimension and visibility checks.
        # Linearize this read at data_version, with no further SQLite reads.
        now = None
        scan_cache = self._scan
        if (
            ids_only
            and approximate
            and limit <= ef_search
            and not history
            and not reinforce
            and text is near is episode is since is until is modality is fact is None
            and self.limits.index_bytes is None
            and type(space) is str
            and type(vector) in (list, tuple)
            and hasattr(scan_cache.buffer, "ann_ids")
            and not self._db.in_transaction
        ):
            vector = tuple(map(float, vector))
            norm = math.hypot(*vector)
            now = finite(self._clock(), "clock")
            index = self._indexes.get(space)
            if (
                index
                and index.count > ef_search
                and norm
                and math.isfinite(norm)
                and scan_cache.start <= now < scan_cache.deadline
                and scan_cache.key
                == (
                    space,
                    None,
                    len(vector),
                    self._db.total_changes,
                    self._db.execute("PRAGMA data_version").fetchone()[0],
                )
            ):
                return scan_cache.buffer.ann_ids(
                    index.graph,
                    vector,
                    norm,
                    now,
                    self.policy.half_life_s,
                    limit,
                    ef_search,
                    index.cutoff,
                )

        clauses = []
        args = []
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
            if now is None:
                now = finite(self._clock(), "clock")
            clauses.append("(expires IS NULL OR expires>?)")
            args.append(now)
            if not history:
                clauses.append(intelligence.CURRENT)
                args.extend([now, now, now])
            if query:
                self._dimensions(space, len(query), create=False)
            index = self._indexes.get(space) if approximate else None
            if approximate and index is None:
                raise RuntimeError("call build_vector_index(space) before approximate search")
            scan = None
            if (
                query
                and (
                    not approximate
                    or episode is not None
                    or hasattr(self._native, "SCAN_SHORTLIST")
                )
                and not reinforce
                and not history
                and all(v is None for v in (text, near, since, until, modality, fact))
                and self.limits.index_bytes is None
                and hasattr(self._native, "Scan")
            ):
                scan = self._scan.get(
                    db,
                    self._native,
                    space,
                    len(query),
                    now,
                    episode,
                    clustered=approximate and episode is None,
                )
            winners = retrieval.top_k(
                db,
                scan=scan,
                shortlist=episode is None,
                where=" AND ".join(clauses),
                history=history,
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
                ids_only=ids_only,
            )
            if ids_only:
                return winners
            hits = [self._snapshot(row, now, sim) for row, sim in winners]
            if reinforce:
                for item in hits:
                    base = priority(item.importance, item.confidence, item.hits + 1)
                    db.execute(
                        "UPDATE memories SET hits=hits+1,base=?,touched=?,expires=? WHERE id=?",
                        (base, now, self.policy.expiry(base, now, item.pinned), item.id),
                    )
            return hits

    @telemetry.measured
    def get(self, key: int) -> Memory | None:
        """Inspect a non-expired record by id, including history, without reinforcement."""
        now = finite(self._clock(), "clock")
        row = self._db.execute(
            f"""SELECT *,{intelligence.CURRENT} AS is_current FROM memories
                WHERE id=? AND (expires IS NULL OR expires>?)""",
            (now, now, now, key, now),
        ).fetchone()
        return self._snapshot(row, now, None) if row else None

    @telemetry.measured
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

    @telemetry.measured
    def forget(self, key: int) -> bool:
        """Explicit deletion also applies to pins. Never promotes an obsolete fact."""
        with self._transaction() as db:
            return db.execute("DELETE FROM memories WHERE id=?", (key,)).rowcount == 1

    @telemetry.measured
    def purge(self, key: int) -> int:
        """Remove an observation and all dependent claims. Return the deleted row count."""
        if type(key) is not int or not 0 < key < 2**63:
            raise ValueError("expected a positive observation ID")
        with self._transaction() as db:
            count = security.purge(db, key)
        if count:
            self._indexes.clear()
            self._scan = retrieval.ScanCache()
        return count

    @telemetry.measured
    def maintain(self, *, max_rows: int | None = None) -> dict[str, int]:
        """Run the same expiration, cooling and pressure pass as a write."""
        if max_rows is not None and (type(max_rows) is not int or not 0 < max_rows < 2**63):
            raise ValueError("max_rows must be a positive integer")
        with self._transaction() as db:
            return retention.maintain(
                db, self.policy, finite(self._clock(), "clock"), max_rows=max_rows
            )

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

    @telemetry.measured
    def compact(self) -> None:
        """Rebuild the SQLite file to return free pages to disk. Requires temporary space."""
        self._require_writer()
        self._db.execute("VACUUM")

    def health_check(self) -> dict:
        """Report SQLite quick-check and runtime settings without reading media."""
        with self._transaction(write=False) as db:
            check = db.execute("PRAGMA quick_check").fetchone()[0]
            return {
                "ok": check == "ok",
                "encrypted": self._key is not None,
                "read_only": self._read_only,
                "quick_check": check,
                "schema_version": db.execute("PRAGMA user_version").fetchone()[0],
                "journal_mode": db.execute("PRAGMA journal_mode").fetchone()[0],
                "synchronous": db.execute("PRAGMA synchronous").fetchone()[0],
                "page_bytes": db.execute("PRAGMA page_count").fetchone()[0]
                * int(db.execute("PRAGMA page_size").fetchone()[0]),
                **self.stats(),
            }

    @telemetry.measured
    def check_integrity(self) -> bool:
        """Run full checks. Raise on corruption, including index or payload mismatch."""
        with self._transaction() as db:
            return recovery.check(db)

    @telemetry.measured
    def rebuild_indexes(self) -> None:
        """Recreate derived text and spatial indexes, rolling back on any error."""
        with self._transaction() as db:
            recovery.rebuild(db)

    @telemetry.measured
    def backup(self, destination: str | Path, *, key: bytes | None = None) -> Path:
        """Publish a verified snapshot without replacing an existing path."""
        self._require_writer()
        return recovery.snapshot(
            self._db,
            destination,
            key=self._key if key is None else key,
            encrypt_plaintext=self._key is None and key is not None,
        )

    @staticmethod
    def upgrade(
        source: str | Path, destination: str | Path, *, key: bytes | None = None
    ) -> Path:
        """Upgrade a trusted file into a new verified copy without editing the source."""
        with closing(security.connect(source, read_only=True, key=key)) as original:
            return recovery.snapshot(original, destination, key=key, include_legacy=True)

    @staticmethod
    def restore(
        backup: str | Path, destination: str | Path, *, key: bytes | None = None
    ) -> Path:
        """Restore with a fresh sender ID, preserving inbound cursors and the backup."""
        with closing(security.connect(backup, read_only=True, key=key)) as source:
            return recovery.snapshot(source, destination, key=key, new_replica=True)
