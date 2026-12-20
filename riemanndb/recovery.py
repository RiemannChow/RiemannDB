"""Consistency checks and non-overwriting snapshot publication."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import struct
import tempfile
import zlib
from contextlib import closing
from pathlib import Path

from . import codec, schema, security
from .model import Policy


class IntegrityError(sqlite3.DatabaseError):
    """A RiemannDB invariant failed. Preserve the original before attempting repair."""


def unpack_payload(data: bytes | None, compressed: bool, digest: bytes | None) -> bytes:
    if data is None and digest is None:
        return b""
    if data is None or digest is None:
        raise IntegrityError("payload or digest missing")
    try:
        content = zlib.decompress(data) if compressed else data
    except zlib.error as exc:
        raise IntegrityError("invalid compressed payload") from exc
    if hashlib.sha256(content).digest() != digest:
        raise IntegrityError("payload checksum mismatch")
    return content


def _finite_json(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite metadata")
    return number


def checked_vector(key, blob, cold, dimensions):
    if (
        type(dimensions) is not int
        or not 1 <= dimensions <= 16384
        or not isinstance(blob, bytes)
        or len(blob) != dimensions * (1 if cold else 4)
    ):
        raise IntegrityError(f"invalid vector encoding on memory {key}")
    values = struct.unpack(f"{dimensions}b" if cold else f"<{dimensions}f", blob)
    norm = math.hypot(*values)
    if (
        not norm
        or not math.isfinite(norm)
        or (max(map(abs, values)) != 127 if cold else not math.isclose(norm, 1, rel_tol=1e-5))
    ):
        raise IntegrityError(f"invalid vector norm on memory {key}")
    return values


def checked_metadata(key, meta):
    try:
        if isinstance(meta, str):
            value = json.loads(meta, parse_float=_finite_json, parse_constant=_finite_json)
            if isinstance(value, dict):
                return value
    except (ValueError, RecursionError) as exc:
        raise IntegrityError(f"invalid metadata on memory {key}") from exc
    raise IntegrityError(f"invalid metadata on memory {key}")


def verify_digest(key, meta, blob, digest):
    if codec.content_digest(meta, blob) != digest:
        raise IntegrityError(f"damaged metadata or vector on memory {key}")


def _structures(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    triggers = {
        row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
    }
    required = {
        "inserted",
        "resized",
        "deleted",
        "retire_event",
        "retire_fact",
        "retract",
        "withdraw_fact",
        "withdraw_claim",
    }
    if "withdrawal_links" in tables:
        required.add("preserve_withdrawals")
        if db.execute("SELECT 1 FROM withdrawal_links WHERE remote_id<=0 LIMIT 1").fetchone():
            raise IntegrityError("invalid withdrawal reference")
    if not required.issubset(triggers):
        raise IntegrityError("missing maintenance trigger")
    if (
        "storage_policy" in tables
        and not db.execute(
            "SELECT 1 FROM storage_policy WHERE id=1 AND ceiling>reserve AND reserve>=0"
        ).fetchone()
    ):
        raise IntegrityError("invalid storage policy")
    if db.execute("""SELECT 1 FROM spaces WHERE typeof(dimensions)!='integer' OR dimensions NOT BETWEEN 1 AND 16384
        UNION ALL SELECT 1 FROM memories WHERE active NOT IN (0,1) OR pinned NOT IN (0,1)
            OR hits<0 OR size<0 OR confidence NOT BETWEEN 0 AND 1 OR importance NOT BETWEEN 0 AND 1
            OR (x IS NULL)!=(y IS NULL) OR (x IS NULL)!=(z IS NULL)
            OR max(abs(x),abs(y),abs(z))>1e30 OR length(event_key)!=32 OR length(fingerprint)!=32
        UNION ALL SELECT 1 FROM retired WHERE length(event_key)!=32 OR typeof(event_key)!='blob'
        UNION ALL SELECT 1 FROM redactions WHERE length(digest)!=32
        UNION ALL SELECT 1 FROM media WHERE compressed NOT IN (0,1)
        UNION ALL SELECT 1 FROM sync_progress WHERE length(peer)!=32 OR peer GLOB '*[^a-f0-9]*'
        UNION ALL SELECT 1 FROM origins WHERE remote_id<=0
        UNION ALL SELECT 1 FROM claims c JOIN memories m ON m.id=c.id
            WHERE m.text!=c.value OR m.modality!='claim' OR m.source IS NULL
        UNION ALL SELECT 1 FROM graph_cache g WHERE nodes<0 OR cutoff<0 OR length(digest)!=32
            OR (SELECT count(*) FROM graph_chunks c WHERE c.space=g.space)!=(nodes+127)/128
        UNION ALL SELECT 1 FROM graph_chunks c JOIN graph_cache g USING(space)
            WHERE c.seq<0 OR c.seq>=(g.nodes+127)/128 OR length(c.links)=0 LIMIT 1""").fetchone():
        raise IntegrityError("invalid memory, event, replica or index structure")
    for row in db.execute(
        "SELECT id,metadata,observed,touched,base,expires,received FROM memories"
    ):
        try:
            checked_metadata(row[0], row[1])
            if any(v is not None and not math.isfinite(v) for v in row[2:]):
                raise ValueError("invalid numeric field")
        except (ValueError, TypeError, RecursionError) as exc:
            raise IntegrityError(f"invalid metadata or timestamp on memory {row[0]}") from exc
    if "content_checks" in tables:
        for key, meta, blob, digest in db.execute(
            "SELECT id,metadata,vector,c.digest FROM content_checks c JOIN memories USING(id)"
        ):
            verify_digest(key, meta, blob, digest)


def check(db: sqlite3.Connection) -> bool:
    """Run inside a write transaction for the FTS5 integrity-check command."""
    schema.verify_format(db)
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise IntegrityError("SQLite integrity check failed")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise IntegrityError("foreign key violation")
    config = db.execute("SELECT policy,used FROM config WHERE id=1").fetchone()
    if config is None:
        raise IntegrityError("missing database configuration")
    try:
        policy = Policy(**json.loads(config[0]))
    except (ValueError, TypeError) as exc:
        raise IntegrityError("invalid policy") from exc
    if (
        config[1] != db.execute("SELECT coalesce(sum(size),0) FROM memories").fetchone()[0]
        or config[1] > policy.budget_bytes
    ):
        raise IntegrityError("inconsistent storage accounting")
    if db.execute("""SELECT 1 FROM memories m LEFT JOIN spaces s ON s.name=m.space
        WHERE (m.space IS NULL) != (m.vector IS NULL)
        OR m.cold != (m.stage >= 2)
        OR length(m.vector) != s.dimensions * CASE WHEN m.cold THEN 1 ELSE 4 END
        OR (m.event_key IS NULL) != (m.fingerprint IS NULL)
        OR (m.event_key IS NULL) != (m.received IS NULL)
        OR m.event_key IN (SELECT event_key FROM retired)
        OR (m.active AND m.fact IN (SELECT fact FROM tombstones)) LIMIT 1""").fetchone():
        raise IntegrityError("invalid vector, event or fact state")
    if db.execute("""SELECT 1 FROM claim_heads h
        LEFT JOIN claims c ON c.id=h.head LEFT JOIN memories m ON m.id=h.head
        WHERE h.head IS NOT NULL AND (c.id IS NULL OR m.source IS NOT h.source
            OR h.subject!=c.subject OR h.attribute!=c.attribute OR h.observed!=m.observed
            OR h.confidence!=m.confidence)
        UNION ALL SELECT 1 FROM claims c JOIN memories m ON c.id=m.id
        LEFT JOIN claim_heads h ON h.subject=c.subject AND h.attribute=c.attribute AND h.source=m.source
        WHERE h.source IS NULL OR m.observed>h.observed OR c.valid_until<=m.observed
        LIMIT 1""").fetchone():
        raise IntegrityError("invalid claim state")
    if db.execute("""SELECT 1 FROM config WHERE replica IS NULL OR length(replica)!=32
        OR replica GLOB '*[^a-f0-9]*' OR replica IN (SELECT peer FROM sync_progress)
        UNION ALL SELECT 1 FROM outbox o LEFT JOIN memories m ON o.local_id=m.id
        WHERE (m.id IS NULL AND o.removed=0) OR o.local_id IN (SELECT local_id FROM origins)
        LIMIT 1""").fetchone():
        raise IntegrityError("invalid replica or publication state")
    for key, blob, cold, dimensions in db.execute(
        """SELECT m.id,m.vector,m.cold,s.dimensions FROM memories m
           JOIN spaces s ON s.name=m.space"""
    ):
        checked_vector(key, blob, cold, dimensions)
    _structures(db)
    for key, data, compressed, digest in db.execute(
        """SELECT id,payload,compressed,digest FROM memories LEFT JOIN media USING(id)
           WHERE payload IS NOT NULL OR digest IS NOT NULL"""
    ):
        try:
            unpack_payload(data, compressed, digest)
        except IntegrityError as exc:
            raise IntegrityError(f"damaged media on memory {key}") from exc

    db.execute("INSERT INTO words(words) VALUES('integrity-check')")
    if db.execute("SELECT rtreecheck('points')").fetchone()[0] != "ok":
        raise IntegrityError("spatial index is damaged")
    if (
        db.execute("""SELECT 1 FROM memories m LEFT JOIN points p ON p.id=m.id
        WHERE (m.x IS NULL) != (p.id IS NULL) OR m.x NOT BETWEEN p.x0 AND p.x1
        OR m.y NOT BETWEEN p.y0 AND p.y1 OR m.z NOT BETWEEN p.z0 AND p.z1 LIMIT 1""").fetchone()
    ):
        raise IntegrityError("spatial index is inconsistent")
    for key, text, body in db.execute(
        "SELECT m.id,m.text,w.body FROM memories m LEFT JOIN words w ON w.rowid=m.id"
    ):
        if codec.tokens(text) != body:
            raise IntegrityError(f"text index mismatch on memory {key}")
    if db.execute("""SELECT 1 FROM words WHERE rowid NOT IN (SELECT id FROM memories)
        UNION ALL SELECT 1 FROM points WHERE id NOT IN (SELECT id FROM memories) LIMIT 1""").fetchone():
        raise IntegrityError("orphan index entries")
    return True


def rebuild(db: sqlite3.Connection) -> None:
    """Recreate both virtual tables from authoritative rows, then verify."""
    db.execute("DROP TABLE IF EXISTS words")
    db.execute("DROP TABLE IF EXISTS points")
    for sql in schema.SCHEMA:
        if sql.startswith("CREATE VIRTUAL TABLE"):
            db.execute(sql)
    db.executemany(
        "INSERT INTO words(rowid,body) VALUES(?,?)",
        ((key, codec.tokens(text)) for key, text in db.execute("SELECT id,text FROM memories")),
    )
    db.execute("INSERT INTO points SELECT id,x,x,y,y,z,z FROM memories WHERE x IS NOT NULL")
    check(db)


def snapshot(
    source: sqlite3.Connection,
    destination: str | Path,
    *,
    key: bytes | None = None,
    encrypt_plaintext: bool = False,
    include_legacy: bool = False,
    new_replica: bool = False,
) -> Path:
    """Copy into a private sibling, validate it, then atomically publish a new name."""
    target = Path(destination).absolute()
    if target.exists():
        raise FileExistsError(target)
    if source.in_transaction:
        raise RuntimeError("cannot copy during an open transaction")
    if source.execute("PRAGMA user_version").fetchone()[0] not in range(
        1 if include_legacy else 2, schema.VERSION + 1
    ):
        raise ValueError("unsupported snapshot version")
    with tempfile.TemporaryDirectory(prefix=".riemanndb-", dir=target.parent) as tmp:
        stage = Path(tmp) / "snapshot"
        if encrypt_plaintext:
            security.export(source, stage, key)
        with closing(security.connect(stage, key=key)) as copy:
            if not encrypt_plaintext:
                source.backup(copy, pages=128)
            copy.execute("PRAGMA journal_mode=DELETE")
            with copy:
                copy.execute("BEGIN IMMEDIATE")
                schema.migrate(copy)
                check(copy)
                if new_replica:
                    # A snapshot can reuse both local IDs and sequences already
                    # acknowledged by a receiver. Never resume the old feed.
                    copy.execute("""CREATE TABLE IF NOT EXISTS lineage(
                        id INTEGER PRIMARY KEY CHECK(id=1), parent TEXT NOT NULL,
                        generation INTEGER NOT NULL CHECK(generation>0))""")
                    copy.execute("""INSERT OR REPLACE INTO lineage SELECT 1, replica,
                        coalesce((SELECT generation FROM lineage),0)+1 FROM config""")
                    copy.execute("UPDATE config SET replica=lower(hex(randomblob(16)))")
                    from .governance import exists

                    if exists(copy, "receiver_ack"):
                        copy.execute("DELETE FROM receiver_ack")
                        copy.execute("UPDATE feed_floor SET seq=0")
        if key is not None:
            with closing(security.connect(stage, key=key, read_only=True)) as verified:
                schema.verify_format(verified)
                if verified.execute("PRAGMA cipher_integrity_check").fetchone():
                    raise IntegrityError("snapshot page verification failed")
        stage.chmod(0o600)
        with stage.open("rb") as f:
            os.fsync(f.fileno())
        # link() fails atomically if another caller already created the destination.
        os.link(stage, target)
        if hasattr(os, "O_DIRECTORY"):
            directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    return target
