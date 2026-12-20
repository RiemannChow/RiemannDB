"""Persistent main-file admission policy, independent of logical retention."""

from __future__ import annotations

from .retention import CapacityError


def policy(db, local=None):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='storage_policy'"
    ).fetchone():
        return local, 0
    row = db.execute("SELECT ceiling,reserve FROM storage_policy WHERE id=1").fetchone()
    if not row:
        return local, 0
    return min(row[0], local or row[0]), row[1]


def configure(db, limit, reserve):
    if type(reserve) is not int or reserve < 0:
        raise ValueError("expected a nonnegative reserve")
    if limit is None:
        if reserve:
            raise ValueError("reserve requires a shared limit")
        db.execute("DROP TABLE IF EXISTS storage_policy")
        return
    if type(limit) is not int or not reserve < limit < 2**63:
        raise ValueError("expected a byte limit greater than the reserve")
    page = int(db.execute("PRAGMA page_size").fetchone()[0])
    db.execute("""CREATE TABLE IF NOT EXISTS storage_policy (
        id INTEGER PRIMARY KEY CHECK(id=1), ceiling INTEGER NOT NULL,
        reserve INTEGER NOT NULL CHECK(reserve>=0 AND reserve<ceiling))""")
    db.execute("INSERT OR REPLACE INTO storage_policy VALUES(1,?,?)", (limit, reserve))
    if db.execute("PRAGMA page_count").fetchone()[0] * page > limit:
        raise CapacityError("compact the file or choose a larger shared limit")
    check_reserve(db, limit, reserve)


def check_reserve(db, limit, reserve):
    if not reserve:
        return
    page = int(db.execute("PRAGMA page_size").fetchone()[0])
    live = (
        db.execute("PRAGMA page_count").fetchone()[0]
        - db.execute("PRAGMA freelist_count").fetchone()[0]
    )
    if live * page + reserve > min(limit // page, 4294967294) * page:
        raise CapacityError("write would consume reserved maintenance pages")


def breakdown(db):
    # dbstat is optional on embedded SQLite builds. All pages still count
    # towards the cap when the per-object breakdown is unavailable.
    if not db.execute("SELECT 1 FROM pragma_module_list WHERE name='dbstat'").fetchone():
        return None
    groups = dict.fromkeys(("retry", "sync", "indexes", "data", "system"), 0)
    for name, table, kind, size in db.execute("""
        SELECT s.name,m.tbl_name,m.type,sum(s.pgsize)
        FROM dbstat s LEFT JOIN sqlite_master m ON m.name=s.name GROUP BY s.name
    """):
        if table == "retired":
            group = "retry"
        elif table in (
            "origins",
            "lineage",
            "feed_floor",
            "feed_baseline",
            "receiver_ack",
            "outbox",
            "fact_versions",
            "fact_withdrawals",
            "sync_progress",
            "retired_peers",
            "withdrawal_links",
            "tombstones",
            "redactions",
        ):
            group = "sync"
        elif kind == "index" or name.startswith(("words_", "points_", "graph_")):
            group = "indexes"
        elif table in (
            "memories",
            "content_checks",
            "media",
            "evidence",
            "claims",
            "claim_heads",
            "source_trust",
            "spaces",
        ):
            group = "data"
        else:
            group = "system"
        groups[group] += size
    return groups
