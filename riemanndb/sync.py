"""Opt-in, ordered, one-hop change feeds between trusted local databases."""

from __future__ import annotations

import base64
import hmac
import json
import re
import sys
from dataclasses import dataclass

from . import governance, intelligence, recovery, security, storage
from .model import finite
from .retention import CapacityError

MAX_PACKET = 32 * 1024**2
MAX_ROWS = 512
_DOMAIN = b"RiemannDB-feed-v1\x00"


@dataclass(frozen=True)
class SyncResult:
    """Durable cursor to acknowledge, with counts for this transaction only."""

    cursor: int
    inserted: int = 0
    removed: int = 0
    skipped: int = 0


def _integer(value, minimum=1, maximum=2**63 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid change feed integer")
    return value


def cursor(db, peer):
    if not isinstance(peer, str) or not re.fullmatch("[a-f0-9]{32}", peer):
        raise ValueError("expected a replica ID")
    row = db.execute("SELECT cursor FROM sync_progress WHERE peer=?", (peer,)).fetchone()
    return row[0] if row else 0


def _retired(db, peer):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='retired_peers'"
        ).fetchone()
        and db.execute("SELECT 1 FROM retired_peers WHERE peer=?", (peer,)).fetchone()
    )


def retire(db, peer):
    """Local operator action only. A new sender cannot retire another peer."""
    if not cursor(db, peer):
        raise ValueError("unknown peer")
    if _retired(db, peer):
        return 0
    db.execute("""CREATE TABLE IF NOT EXISTS retired_peers (
        peer TEXT PRIMARY KEY REFERENCES sync_progress(peer)) WITHOUT ROWID""")
    db.execute("INSERT INTO retired_peers VALUES(?)", (peer,))
    roots = [
        row[0]
        for row in db.execute(
            """SELECT local_id FROM origins WHERE peer=?
        UNION SELECT child FROM withdrawal_links WHERE peer=?""",
            (peer, peer),
        )
    ]
    # Replacing an entire feed is not a withdrawal of each fact. Preserve
    # genuine deletion cutoffs but allow verified snapshot facts to be replayed.
    db.execute(
        """UPDATE memories SET active=0 WHERE fact IS NOT NULL AND id IN
        (SELECT local_id FROM origins WHERE peer=?)""",
        (peer,),
    )
    count = security.erase(db, roots)
    if count:
        security.finish_purge(db)
    return count


def publish(db, keys, now):
    """Enrol observations without silently disclosing their dependencies."""
    count = 0
    for key in keys:
        _integer(key)
        if db.execute("SELECT 1 FROM origins WHERE local_id=?", (key,)).fetchone():
            raise ValueError("cannot relay an imported observation")
        chain = intelligence.trace(db, key, now)
        existing = db.execute("SELECT removed FROM outbox WHERE local_id=?", (key,)).fetchone()
        if existing and not existing[0]:
            continue
        if existing or not all(node.current for node in chain):
            raise ValueError("cannot publish a withdrawn or superseded observation")
        for node in chain[:-1]:
            if not db.execute(
                "SELECT 1 FROM outbox WHERE local_id=? AND removed=0", (node.id,)
            ).fetchone():
                raise ValueError("publish evidence before its claim")
        db.execute("INSERT INTO outbox(local_id) VALUES(?)", (key,))
        count += 1
    return count


def _expired_claim(db, key):
    """Express supersession without sending an expired value or its identity fields."""
    previous = db.execute(
        """SELECT prev.id FROM claims cur JOIN memories m ON m.id=cur.id
           JOIN claims prev ON prev.subject=cur.subject AND prev.attribute=cur.attribute
           JOIN memories p ON p.id=prev.id AND p.source=m.source
           JOIN outbox o ON o.local_id=prev.id AND o.removed=0
           WHERE cur.id=? AND prev.id<cur.id ORDER BY prev.id DESC LIMIT 1""",
        (key,),
    ).fetchone()
    if previous is None:
        return None
    # An expired v1 entry is skipped by older receivers. Patched receivers
    # also invalidate the previous vote, even if they never saw the new one.
    return [{"supersedes": previous[0]}, None, -sys.float_info.max]


def _withdrawal(db, key):
    # Older format-7 files opened read-only may predate fact markers.
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fact_versions'"
    ).fetchone():
        return None
    row = db.execute(
        """SELECT digest,observed FROM fact_versions v WHERE id=?
        AND NOT EXISTS (SELECT 1 FROM memories WHERE id=v.id)""",
        (key,),
    ).fetchone()
    if row:
        return {"withdraw_fact": [row[0].hex(), row[1]]}
    return None


def _apply_withdrawal(db, marker):
    if set(marker) != {"withdraw_fact"}:
        raise ValueError("invalid withdrawal")
    encoded, ts = marker["withdraw_fact"]
    if not isinstance(encoded, str) or not re.fullmatch("[0-9a-f]{64}", encoded):
        raise ValueError("invalid fact marker")
    digest = bytes.fromhex(encoded)
    observed = finite(ts, "observation time")
    db.execute(
        """INSERT INTO fact_withdrawals VALUES(?,?)
        ON CONFLICT(digest) DO UPDATE SET observed=max(observed,excluded.observed)""",
        (digest, observed),
    )
    db.execute(
        """UPDATE memories SET active=0 WHERE active=1 AND id IN
        (SELECT id FROM fact_versions WHERE digest=? AND observed<=?)""",
        (digest, observed),
    )


def _describe(db, key, now, *, binary=None, streaming=False):
    try:
        chain = intelligence.trace(db, key, now)
    except KeyError:
        return _expired_claim(db, key)
    node = chain[-1]
    row = db.execute(
        """SELECT m.*,s.dimensions FROM memories m LEFT JOIN spaces s ON s.name=m.space
           WHERE m.id=?""",
        (key,),
    ).fetchone()
    metadata = recovery.checked_metadata(key, row["metadata"])
    vector = None
    if row["space"] is not None or row["vector"] is not None:
        vector = recovery.checked_vector(key, row["vector"], row["cold"], row["dimensions"])
    # Older read-only files can lack the table, and legacy rows may have no
    # digest. Never replace an existing checksum with one from damaged bytes.
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='content_checks'"
    ).fetchone():
        check = db.execute("SELECT digest FROM content_checks WHERE id=?", (key,)).fetchone()
        if check:
            recovery.verify_digest(key, row["metadata"], row["vector"], check[0])
    props = {
        "text": row["text"],
        "source": row["source"] or "default",
        "modality": row["modality"],
        "metadata": metadata,
        "episode": row["episode"],
        "observed_at": row["observed"],
        "frame": row["frame"],
        "position": None if row["x"] is None else [row["x"], row["y"], row["z"]],
        "fact": row["fact"],
        "confidence": row["confidence"],
        "importance": row["importance"],
        "vector": vector,
        "space": row["space"] or "default",
    }
    if streaming:
        payload = None  # The streaming reader verifies payloads directly from this snapshot.
    else:
        media = db.execute(
            """SELECT payload,compressed,digest FROM memories LEFT JOIN media USING(id)
            WHERE id=?""",
            (key,),
        ).fetchone()
        payload = recovery.unpack_payload(*media)
    if binary is None:
        props["payload"] = base64.b64encode(payload).decode("ascii")
    else:
        binary.append(payload)
    claim = None
    if node.subject is not None:
        claim = [node.subject, node.property, node.valid_until, node.parents]
    return [props, claim, row["expires"]]


def export(db, replica, now, after, limit, secret, max_bytes):
    security.raw_key(secret)
    _integer(after, 0)
    _integer(limit, 1, MAX_ROWS)
    _integer(max_bytes, 1, MAX_PACKET)
    entries = []
    boundary = governance.boundary(db, after)
    header = f'["{replica}",{boundary},['.encode()
    size = len(header) + 2 + len(_DOMAIN) + 32
    for seq, key, removed in db.execute(
        "SELECT seq,local_id,removed FROM outbox WHERE seq>? ORDER BY seq LIMIT ?",
        (after, limit),
    ):
        value = _withdrawal(db, key) if removed else _describe(db, key, now)
        item = json.dumps(
            [seq, key, value], ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        size += len(item) + bool(entries)
        if size > max_bytes:
            if entries:
                break
            raise CapacityError("one change exceeds the packet limit")
        entries.append(item)
    if not entries:
        if isinstance(boundary, int):
            return None
        item = json.dumps([boundary[1], 1, {"checkpoint": True}]).encode()
        if size + len(item) > max_bytes:
            raise CapacityError("checkpoint exceeds packet limit")
        entries.append(item)
    body = _DOMAIN + header + b",".join(entries) + b"]]"
    return hmac.digest(secret, body, "sha256") + body


def _decode(packet, peer, secret):
    security.raw_key(secret)
    if type(packet) is not bytes or not 32 < len(packet) <= MAX_PACKET:
        raise ValueError("invalid change packet size")
    body = packet[32:]
    if not hmac.compare_digest(packet[:32], hmac.digest(secret, body, "sha256")):
        raise ValueError("change authentication failed")
    if not body.startswith(_DOMAIN):
        raise ValueError("unsupported change format")
    return validate(json.loads(body[len(_DOMAIN) :]), peer)


def validate(message, peer):
    sender, after, entries = message
    if sender != peer:
        raise ValueError("unexpected replica")
    low = 0
    if isinstance(after, list):
        after, low = after
        _integer(low)
    seq = _integer(after, 0)
    _integer(len(entries), 1, MAX_ROWS)
    for change, key, _ in entries:
        seq = _integer(change, seq + 1)
        _integer(key)
    return after, entries, low


def _local(db, peer, key):
    row = db.execute(
        "SELECT local_id FROM origins WHERE peer=? AND remote_id=?", (peer, _integer(key))
    ).fetchone()
    return row[0] if row else None


def _invalidate(db, peer, key, value):
    """Keep older claims as history but stop counting them as current evidence."""
    props, claim, _ = value
    if "supersedes" in props:
        prior = _integer(props["supersedes"], maximum=key - 1)
        db.execute(
            """UPDATE memories SET active=0 WHERE id IN (
            SELECT o.local_id FROM origins o JOIN claim_heads h ON h.head=o.local_id
            WHERE o.peer=? AND o.remote_id=?)""",
            (peer, prior),
        )
    elif claim is not None:
        # Expired in transit or missing a parent on this receiver. Match only
        # the previous vote from this exact peer, subject, property and source.
        db.execute(
            """UPDATE memories SET active=0 WHERE id IN (
            SELECT h.head FROM claim_heads h JOIN origins o ON o.local_id=h.head
            WHERE o.peer=? AND o.remote_id<? AND h.subject=? AND h.attribute=? AND h.source=?)""",
            (peer, key, claim[0], claim[1], f"{peer}/{props['source']}"),
        )


def _insert(owner, db, peer, key, value, now, binary):
    props, claim, expiry = value
    if "supersedes" in props:
        return None
    if expiry is not None and finite(expiry, "expiry") <= now:
        return None
    assertion = None
    if claim is not None:
        subject, attribute, until, evidence = claim
        if until is not None and finite(until, "valid_until") <= now:
            return None
        parents = []
        for remote in evidence:
            parent = _local(db, peer, remote)
            if parent is None:
                return None
            try:
                intelligence.trace(db, parent, now)
            except KeyError:
                return None
            parents.append(parent)
        ttl = None if until is None else until - props["observed_at"]
        assertion = (subject, attribute, props["text"], ttl, tuple(parents))
    props = {
        **props,
        "source": f"{peer}/{props['source']}",
        "payload": binary
        if binary is not None
        else base64.b64decode(props["payload"], validate=True),
    }
    # Local pinning, hit counts and trust are never inherited from another device.
    local = owner._insert(db, now, assertion, (peer, key), pinned=False, **props)
    if expiry is not None:
        db.execute(
            """UPDATE memories SET expires=? WHERE id=? AND
                     (expires IS NULL OR expires>?)""",
            (expiry, local, expiry),
        )
    return local


def apply(owner, db, packet, peer, secret):
    return apply_entries(owner, db, peer, *_decode(packet, peer, secret))


def apply_entries(owner, db, peer, after, entries, low=0, *, binary=None):
    progress = cursor(db, peer)
    if _retired(db, peer):
        raise ValueError("retired peer")
    if owner.replica_id == peer:
        raise ValueError("cannot import from the same database lineage")
    last = entries[-1][0]
    if last <= progress:
        return SyncResult(progress)
    if after != progress:
        raise ValueError("cursor mismatch: request a packet from the committed cursor")
    now = owner._before_write(db)
    db.execute("INSERT OR IGNORE INTO sync_progress VALUES(?,0)", (peer,))
    governance.accept(db, peer, progress, low)
    added = []
    removed = skipped = 0
    # Apply in sequence order. Moving a withdrawal ahead of a replacement can
    # create a tombstone that wrongly blocks an equal-time higher-confidence row.
    for seq, key, value in entries:
        if low and seq == low and value == {"checkpoint": True}:
            continue
        if value is None or isinstance(value, dict):
            roots = [
                row[0]
                for row in db.execute(
                    """SELECT local_id FROM origins WHERE peer=? AND remote_id=?
                   UNION SELECT child FROM withdrawal_links WHERE peer=? AND remote_id=?""",
                    (peer, key, peer, key),
                )
            ]
            removed += security.erase(db, roots)
            if value is not None:
                _apply_withdrawal(db, value)
            continue
        local = _insert(owner, db, peer, key, value, now, binary)
        if local is None:
            _invalidate(db, peer, key, value)
            skipped += 1
        else:
            added.append(local)
    if removed:
        security.finish_purge(db)
    for local in added:
        if not db.execute("SELECT 1 FROM memories WHERE id=?", (local,)).fetchone():
            raise CapacityError("change batch displaced an earlier observation")
    db.execute("UPDATE sync_progress SET cursor=? WHERE peer=?", (last, peer))
    if added:
        storage.check_reserve(db, *storage.policy(db, owner.limits.database_bytes))
    return SyncResult(last, len(added), removed, skipped)
