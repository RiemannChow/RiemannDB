"""Transparent, deterministic resolution of single-valued claims."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass

from . import events


@dataclass(frozen=True)
class Evidence:
    id: int
    source: str | None
    observed_at: float
    confidence: float
    trust: float
    parents: tuple[int, ...]
    subject: str | None
    property: str | None
    value: str | None
    valid_until: float | None
    current: bool


@dataclass(frozen=True)
class Candidate:
    value: str
    confidence: float
    votes: int
    evidence: tuple[Evidence, ...]


@dataclass(frozen=True)
class Recall:
    subject: str
    property: str
    status: str
    value: str | None
    confidence: float
    candidates: tuple[Candidate, ...]
    excluded: int

    @property
    def evidence_count(self) -> int:
        return self.candidates[0].votes if self.candidates else 0

    @property
    def conflicting_observations(self) -> int:
        return sum(c.votes for c in self.candidates[1:])


# Apply the same eligibility rules as resolve() before ranking or limiting
# search results. A broken link invalidates the whole claim. Ordinary memories
# do not need the recursive walk, even in a mixed search.
CURRENT = """(active=1 AND (modality!='claim' OR NOT EXISTS (
    WITH RECURSIVE chain(id) AS (
        SELECT id FROM claims WHERE id=memories.id
        UNION SELECT e.parent FROM evidence e JOIN chain a ON e.child=a.id
    )
    SELECT 1 FROM chain a LEFT JOIN memories m ON m.id=a.id
    LEFT JOIN claims c ON c.id=a.id LEFT JOIN claim_heads h ON h.head=a.id
    WHERE m.id IS NULL OR m.active=0 OR m.observed>? OR m.expires<=?
       OR c.valid_until<=? OR (c.id IS NOT NULL AND h.head IS NULL)
)))"""


def trace(db: sqlite3.Connection, key: int, now: float) -> tuple[Evidence, ...]:
    """Return a DAG in dependency order. A missing or expired link fails closed."""
    rows = db.execute(
        """
        WITH RECURSIVE ancestry(id) AS (
          VALUES (?) UNION SELECT parent FROM evidence JOIN ancestry ON child=ancestry.id
        )
        SELECT a.id,m.source,m.observed,m.confidence,coalesce(t.trust,1),
               c.subject,c.attribute,c.value,c.valid_until,e.parent,
               m.expires,m.id,m.active AND (c.id IS NULL OR h.head IS NOT NULL)
        FROM ancestry a LEFT JOIN memories m ON m.id=a.id
        LEFT JOIN claims c ON c.id=a.id
        LEFT JOIN claim_heads h ON h.head=a.id
        LEFT JOIN source_trust t ON t.source=m.source
        LEFT JOIN evidence e ON e.child=a.id
        ORDER BY a.id,e.parent
    """,
        (key,),
    )
    nodes = {}
    parents = {}
    for (
        node,
        source,
        observed,
        confidence,
        trust,
        subject,
        prop,
        value,
        until,
        parent,
        expiry,
        live,
        current,
    ) in rows:
        if (
            live is None
            or (expiry is not None and expiry <= now)
            or (until is not None and until <= now)
        ):
            raise KeyError(node)
        nodes[node] = (
            source,
            observed,
            confidence,
            trust,
            subject,
            prop,
            value,
            until,
            bool(current),
        )
        if parent is not None:
            parents.setdefault(node, []).append(parent)
    return tuple(
        Evidence(node, *fields[:4], tuple(parents.get(node, ())), *fields[4:])
        for node, fields in nodes.items()
    )


def resolve(
    db, subject, attribute, now, threshold, margin, half_life, include_evidence
) -> Recall:
    """One current vote per source. Shared dependencies cannot amplify a vote."""
    heads = db.execute(
        """SELECT head FROM claim_heads
        WHERE subject=? AND attribute=? AND head IS NOT NULL ORDER BY source""",
        (subject, attribute),
    )
    excluded = 0
    votes = {}
    for (key,) in heads:
        try:
            chain = trace(db, key, now)
        except KeyError:
            excluded += 1
            continue
        if any(not e.current or e.observed_at > now for e in chain):
            excluded += 1
            continue
        # A derived claim cannot outrank the weakest link in its evidence.
        weight = min(
            e.confidence * e.trust * 2 ** (-(now - e.observed_at) / half_life) for e in chain
        )
        if weight <= 0:
            excluded += 1
            continue
        votes.setdefault(chain[-1].value, []).append((weight, key, chain))
    candidates = []
    for value, group in votes.items():
        seen = set()
        weights = []
        nodes = {}
        for weight, _, chain in sorted(group, reverse=True):
            # Treat observations from the same sensor as correlated, even when
            # two different models consume distinct frames from that sensor.
            sources = {e.source for e in chain}
            if seen & sources:
                excluded += 1
                continue
            seen.update(sources)
            weights.append(weight)
            if include_evidence:
                nodes.update((e.id, e) for e in chain)
        score = 0.0
        for weight in weights:
            score += weight * (1 - score)
        candidates.append(
            Candidate(value, score, len(weights), tuple(nodes[i] for i in sorted(nodes)))
        )
    candidates.sort(key=lambda c: (-c.confidence, c.value))
    best = candidates[0] if candidates else None
    status = "unknown"
    if best and best.confidence >= threshold:
        if len(candidates) > 1 and best.confidence <= candidates[1].confidence + margin:
            status = "conflict"
        else:
            status = "probable"
    return Recall(
        subject,
        attribute,
        status,
        best.value if status == "probable" else None,
        best.confidence if best else 0.0,
        tuple(candidates),
        excluded,
    )


def record(db, key, assertion, source, observed, confidence, now):
    subject, attribute, value, ttl, parents = assertion
    until = None if ttl is None else observed + ttl
    if until is not None and (not math.isfinite(until) or until <= observed):
        raise ValueError("invalid validity interval")
    db.execute("INSERT INTO claims VALUES(?,?,?,?,?)", (key, subject, attribute, value, until))
    for parent in parents:
        if parent >= key:
            raise ValueError("evidence must predate this claim")
        trace(db, parent, now)
        db.execute("INSERT INTO evidence VALUES(?,?)", (key, parent))
    removed = events.redaction(db, ("claim", subject, attribute, source))
    if removed is not None:
        db.execute(
            "INSERT INTO claim_heads VALUES(?,?,?,?,0,NULL)",
            (subject, attribute, source, removed),
        )
    db.execute(
        """INSERT INTO claim_heads VALUES(?,?,?,?,?,?)
        ON CONFLICT(subject,attribute,source) DO UPDATE SET
            head=excluded.head,observed=excluded.observed,confidence=excluded.confidence
        WHERE excluded.observed > claim_heads.observed
          OR (excluded.observed=claim_heads.observed AND claim_heads.head IS NOT NULL
              AND excluded.confidence >= claim_heads.confidence)""",
        (subject, attribute, source, observed, confidence, key),
    )
