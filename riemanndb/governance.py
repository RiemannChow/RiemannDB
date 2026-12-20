"""Opt-in receiver acknowledgements and conservative metadata collection."""

from . import metrics, storage
from .model import finite


def exists(db, name):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def floor(db):
    if not exists(db, "feed_floor"):
        return 0
    return db.execute("SELECT seq FROM feed_floor").fetchone()[0]


def acknowledge(db, peer, seq):
    from .sync import _integer, cursor

    cursor(db, peer)
    _integer(seq, 0)
    if db.execute("SELECT 1 FROM config WHERE replica=?", (peer,)).fetchone():
        raise ValueError("cannot acknowledge your own feed")
    if (
        seq
        > db.execute(
            "SELECT coalesce(max(seq),0) FROM sqlite_sequence WHERE name='outbox'"
        ).fetchone()[0]
    ):
        raise ValueError("acknowledgement beyond published sequence")
    if not exists(db, "receiver_ack"):
        db.execute("""CREATE TABLE receiver_ack (
            peer TEXT PRIMARY KEY, seq INTEGER NOT NULL CHECK(seq>=0),
            retired INTEGER NOT NULL DEFAULT 0 CHECK(retired IN (0,1))) WITHOUT ROWID""")
        db.execute("CREATE TABLE feed_floor(seq INTEGER NOT NULL CHECK(seq>=0))")
        db.execute("INSERT INTO feed_floor VALUES(0)")
    if not db.execute(
        """INSERT INTO receiver_ack(peer,seq) VALUES(?,?)
        ON CONFLICT(peer) DO UPDATE SET seq=excluded.seq
        WHERE retired=0 AND seq<=excluded.seq""",
        (peer, seq),
    ).rowcount:
        raise ValueError("retired receiver or regressing acknowledgement")


def retire(db, peer):
    if (
        not exists(db, "receiver_ack")
        or not db.execute("UPDATE receiver_ack SET retired=1 WHERE peer=?", (peer,)).rowcount
    ):
        raise ValueError("unknown receiver")


def collect(db, limit):
    if not exists(db, "receiver_ack"):
        return 0
    # With no active receivers, require a new explicit acknowledgement.
    seq = db.execute("SELECT min(seq) FROM receiver_ack WHERE retired=0").fetchone()[0]
    if not seq:
        return 0
    # Keep the latest independent-writer cutoff for each fact even for new devices.
    rows = db.execute(
        """SELECT o.seq,o.local_id FROM outbox o
        LEFT JOIN fact_versions v ON v.id=o.local_id
        WHERE o.removed=1 AND o.seq<=? AND (v.id IS NULL OR EXISTS (
          SELECT 1 FROM fact_versions newer JOIN outbox p ON p.local_id=newer.id
          WHERE newer.digest=v.digest AND p.removed=1 AND p.seq>o.seq
          AND newer.observed>=v.observed AND NOT EXISTS (
              SELECT 1 FROM memories WHERE id=newer.id)))
        ORDER BY o.seq LIMIT ?""",
        (seq, limit),
    ).fetchall()
    if rows:
        db.execute("UPDATE feed_floor SET seq=max(seq,?)", (rows[-1][0],))
        db.executemany("DELETE FROM outbox WHERE seq=?", ((r[0],) for r in rows))
        db.executemany(
            """DELETE FROM fact_versions WHERE id=?
            AND NOT EXISTS(SELECT 1 FROM memories WHERE id=fact_versions.id)""",
            ((r[1],) for r in rows),
        )
    return len(rows)


def boundary(db, after):
    low = floor(db)
    return [after, low] if after < low else after


def covered(db, peer, low):
    return (
        exists(db, "feed_baseline")
        and db.execute(
            "SELECT 1 FROM feed_baseline WHERE peer=? AND seq>=?", (peer, low)
        ).fetchone()
        is not None
    )


def accept(db, peer, progress, low):
    if progress >= low:
        return
    if not progress:
        db.execute("""CREATE TABLE IF NOT EXISTS feed_baseline(
            peer TEXT PRIMARY KEY REFERENCES sync_progress(peer), seq INTEGER NOT NULL)
            WITHOUT ROWID""")
        db.execute("INSERT OR REPLACE INTO feed_baseline VALUES(?,?)", (peer, low))
    elif not covered(db, peer, low):
        raise ValueError("cursor predates retained withdrawals, reseed a fresh receiver")


def forecast(db, now, local, previous):
    cap, reserve = storage.policy(db, local)
    g = metrics.gauges(db, now, cap)
    used = g["page_bytes"] - g["freelist_bytes"]
    room = max(0, g["page_headroom_bytes"] - reserve) if cap else None
    identity = db.execute("SELECT replica FROM config").fetchone()[0]
    rate = eta = None
    if previous is not None:
        if previous["replica"] != identity:
            raise ValueError("sample belongs to a different replica")
        elapsed = now - finite(previous["time"], "sample time")
        if elapsed <= 0:
            raise ValueError("sample must be earlier")
        rate = (used - finite(previous["occupied"], "occupied")) / elapsed
        if rate > 0 and room is not None:
            eta = room / rate
    return {
        "replica": identity,
        "time": now,
        "occupied": used,
        "available": room,
        "bytes_per_second": rate,
        "seconds_left": 0 if room == 0 else eta,
        "pressure": cap is not None and room <= g["page_limit_bytes"] * 0.2,
        "retained_from": floor(db),
    }
