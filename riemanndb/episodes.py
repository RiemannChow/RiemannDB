"""Deterministic episodic replay, sensor associations and evidence-backed summaries."""

from __future__ import annotations

from . import events, intelligence, recovery, retention, security
from .model import finite


def replay(owner, db, episode, now, after, limit):
    sql = "episode=? AND observed<=? AND (expires IS NULL OR expires>?)"
    args = [episode, now, now]
    if after is not None:
        when, key = after
        if type(key) is not int or key <= 0:
            raise ValueError("expected a positive memory ID")
        sql += " AND (observed,id)>(?,?)"
        args.extend((finite(when, "observed"), key))
    rows = db.execute(
        f"""SELECT *,{intelligence.CURRENT} AS is_current FROM memories
        WHERE {sql} ORDER BY observed,id LIMIT ?""",
        (now, now, now, *args, limit),
    )
    return [owner._snapshot(row, now, None) for row in rows]


def associate(owner, db, key, now, window, limit):
    anchor = db.execute(
        f"""SELECT episode,modality,observed FROM memories WHERE id=?
        AND episode IS NOT NULL AND observed<=? AND (expires IS NULL OR expires>?)
        AND {intelligence.CURRENT}""",
        (key, now, now, now, now, now),
    ).fetchone()
    if not anchor:
        raise KeyError(key)
    episode, modality, at = anchor
    rows = db.execute(
        f"""SELECT *,1 AS is_current FROM memories
        WHERE episode=? AND modality!=? AND observed BETWEEN ? AND ?
        AND (expires IS NULL OR expires>?) AND {intelligence.CURRENT}
        ORDER BY abs(observed-?),id LIMIT ?""",
        (episode, modality, at - window, min(now, at + window), now, now, now, now, at, limit),
    )
    return [owner._snapshot(row, now, None) for row in rows]


def _votes(db, episode, subject, attribute, now):
    # Input labels are application observations, never previously derived votes.
    rows = db.execute(
        """SELECT m.id,m.source,m.observed,m.metadata,m.vector,
        c.digest FROM memories m LEFT JOIN content_checks c ON c.id=m.id
        WHERE m.episode=? AND m.observed<=? AND (m.expires IS NULL OR m.expires>?)
        AND m.active=1 AND m.modality!='claim' AND m.confidence>0
        ORDER BY m.observed DESC,m.id DESC""",
        (episode, now, now),
    )
    votes = {}
    for key, source, at, meta, vector, checksum in rows:
        if not source or source in votes:
            continue
        if checksum is not None:
            recovery.verify_digest(key, meta, vector, checksum)
        fields = recovery.checked_metadata(key, meta)
        if (fields.get("subject"), fields.get("property")) != (subject, attribute):
            continue
        value = fields.get("value")
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ValueError("expected a labeled observation with a text value")
        votes[source] = (key, at, value)
        if len(votes) > 512:
            raise ValueError("split this episode into smaller source groups")
    return list(votes.values())


def consolidate(owner, db, episode, subject, attribute, now, minimum, ttl):
    source = "episode/" + events.digest((episode, subject, attribute)).hex()
    votes = _votes(db, episode, subject, attribute, now)
    prior = db.execute(
        """SELECT h.head,m.active,c.valid_until,m.observed,c.value FROM claim_heads h
        JOIN memories m ON h.head=m.id JOIN claims c ON c.id=m.id
        WHERE h.subject=? AND h.attribute=? AND h.source=? AND m.episode=?""",
        (subject, attribute, source, episode),
    ).fetchone()
    when = max((v[1] for v in votes), default=now)
    until = when + ttl if ttl is not None else None
    if (
        len(votes) < minimum
        or len({v[2] for v in votes}) != 1
        or (until is not None and until <= now)
        or (prior and when < prior[3])
    ):
        # Retain the historical explanation locally and withdraw a published answer.
        if prior and prior[1]:
            db.execute("UPDATE memories SET active=0 WHERE id=?", (prior[0],))
            db.execute(
                """INSERT OR REPLACE INTO outbox(local_id,removed)
                SELECT local_id,1 FROM outbox WHERE local_id=? AND removed=0""",
                (prior[0],),
            )
        return None
    # A removed summary has no live row to compare. Respect both retained
    # and redacted watermarks without creating hidden rows on each retry.
    if (
        prior is None
        and db.execute(
            """SELECT 1 FROM claim_heads WHERE subject=? AND attribute=? AND source=?
            AND observed>=? UNION ALL SELECT 1 FROM redactions WHERE digest=? AND observed>=?""",
            (
                subject,
                attribute,
                source,
                when,
                events.digest(("claim", subject, attribute, source)),
                when,
            ),
        ).fetchone()
    ):
        return None
    parents = tuple(sorted(v[0] for v in votes))
    value = votes[0][2]
    if prior and prior[1] and prior[2] == until and prior[4] == value:
        previous = tuple(
            r[0]
            for r in db.execute(
                "SELECT parent FROM evidence WHERE child=? ORDER BY parent", (prior[0],)
            )
        )
        if previous == parents:
            return prior[0]
    # resolve() caps this confidence at the weakest parent and applies source trust.
    key = owner._insert(
        db,
        now,
        (subject, attribute, value, ttl, parents),
        None,
        value,
        modality="claim",
        source=source,
        observed_at=when,
        episode=episode,
        metadata={"kind": "consolidation", "sources": len(parents)},
    )
    return (
        key if db.execute("SELECT 1 FROM claim_heads WHERE head=?", (key,)).fetchone() else None
    )


def manage(db, policy, episode, action, now):
    if action not in ("pin", "release", "archive", "purge"):
        raise ValueError("unknown episode action")
    if action == "purge":
        keys = [r[0] for r in db.execute("SELECT id FROM memories WHERE episode=?", (episode,))]
        count = security.erase(db, keys)
        if count:
            security.finish_purge(db)
        return count
    rows = db.execute(
        """SELECT id,base,touched,pinned,stage FROM memories
        WHERE episode=? AND (expires IS NULL OR expires>?)
        AND NOT EXISTS(SELECT 1 FROM origins WHERE local_id=memories.id)""",
        (episode, now),
    ).fetchall()
    changed = 0
    for key, base, touched, pinned, stage in rows:
        if action == "archive":
            if stage == 3:
                continue
            retention._advance(db, key, 3)
        else:
            pin = action == "pin"
            if pin == pinned:
                continue
            db.execute(
                "UPDATE memories SET pinned=?,expires=? WHERE id=?",
                (pin, policy.expiry(base, touched, pin), key),
            )
        changed += 1
    return changed
