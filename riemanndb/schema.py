"""Schema v1. Embeddings, R-tree and FTS entries share the observation rowid."""

import hashlib
import sqlite3
import zlib

VERSION = 7
APPLICATION_ID = 0x52444D42

SCHEMA = [
    """CREATE TABLE config (
        id INTEGER PRIMARY KEY CHECK(id=1), policy TEXT NOT NULL,
        used INTEGER NOT NULL DEFAULT 0 CHECK(used >= 0)
    )""",
    "CREATE TABLE spaces (name TEXT PRIMARY KEY, dimensions INTEGER NOT NULL)",
    """CREATE TABLE memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        text TEXT NOT NULL, modality TEXT NOT NULL, observed REAL NOT NULL,
        x REAL, y REAL, z REAL, frame TEXT NOT NULL, episode TEXT, metadata TEXT NOT NULL,
        fact TEXT, active INTEGER NOT NULL, confidence REAL NOT NULL, importance REAL NOT NULL,
        pinned INTEGER NOT NULL, hits INTEGER NOT NULL DEFAULT 0, touched REAL NOT NULL,
        base REAL NOT NULL, expires REAL, cold INTEGER NOT NULL DEFAULT 0,
        space TEXT REFERENCES spaces(name), vector BLOB, size INTEGER NOT NULL
    )""",
    """CREATE TABLE media (
        id INTEGER PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
        payload BLOB NOT NULL, compressed INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE VIRTUAL TABLE words USING fts5(body, tokenize='unicode61')",
    "CREATE VIRTUAL TABLE points USING rtree(id, x0, x1, y0, y1, z0, z1)",
    "CREATE INDEX by_time ON memories(observed)",
    "CREATE INDEX by_space ON memories(space, observed) WHERE space IS NOT NULL",
    "CREATE INDEX by_episode ON memories(episode, observed) WHERE episode IS NOT NULL",
    "CREATE INDEX by_fact ON memories(fact, observed) WHERE fact IS NOT NULL",
    "CREATE UNIQUE INDEX head ON memories(fact) WHERE active=1 AND fact IS NOT NULL",
    "CREATE INDEX expiry ON memories(expires) WHERE expires IS NOT NULL",
    "CREATE INDEX warm ON memories(touched) WHERE cold=0",
    """CREATE TRIGGER inserted AFTER INSERT ON memories BEGIN
        INSERT INTO points SELECT new.id, new.x, new.x, new.y, new.y, new.z, new.z
            WHERE new.x IS NOT NULL;
        UPDATE config SET used=used+new.size;
    END""",
    """CREATE TRIGGER resized AFTER UPDATE OF size ON memories BEGIN
        UPDATE config SET used=used+new.size-old.size;
    END""",
    """CREATE TRIGGER deleted AFTER DELETE ON memories BEGIN
        DELETE FROM words WHERE rowid=old.id;
        DELETE FROM points WHERE id=old.id;
        UPDATE config SET used=used-old.size;
    END""",
]

# Existing v1 files have application_id=0. Upgrade all schema changes and
# payload digests under the constructor's single BEGIN IMMEDIATE transaction.
UPGRADE_V2 = [
    "ALTER TABLE memories ADD COLUMN digest BLOB",
    "ALTER TABLE memories ADD COLUMN event_key BLOB",
    "ALTER TABLE memories ADD COLUMN fingerprint BLOB",
    "ALTER TABLE memories ADD COLUMN received REAL",
    "CREATE UNIQUE INDEX by_event ON memories(event_key) WHERE event_key IS NOT NULL",
    """CREATE TABLE retired (
        event_key BLOB PRIMARY KEY, received REAL NOT NULL
    ) WITHOUT ROWID""",
    "CREATE INDEX retired_age ON retired(received)",
    "CREATE TABLE tombstones (fact TEXT PRIMARY KEY, observed REAL NOT NULL) WITHOUT ROWID",
    """CREATE TRIGGER retire_event AFTER DELETE ON memories
       WHEN old.event_key IS NOT NULL BEGIN
        INSERT INTO retired VALUES(old.event_key,old.received);
    END""",
    """CREATE TRIGGER retire_fact AFTER DELETE ON memories
       WHEN old.active=1 AND old.fact IS NOT NULL BEGIN
        INSERT OR REPLACE INTO tombstones VALUES(old.fact,old.observed);
    END""",
]


def _upgrade_v1(db: sqlite3.Connection) -> None:
    required = {"config", "memories", "media", "spaces", "words", "points"}
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not required.issubset(tables) or db.execute("PRAGMA application_id").fetchone()[0]:
        raise ValueError("not a RiemannDB v1 file")
    for statement in UPGRADE_V2:
        db.execute(statement)
    for key, data, compressed in db.execute("SELECT id,payload,compressed FROM media"):
        raw = zlib.decompress(data) if compressed else data
        db.execute(
            "UPDATE memories SET digest=? WHERE id=?", (hashlib.sha256(raw).digest(), key)
        )
    db.execute(f"PRAGMA application_id={APPLICATION_ID}")
    db.execute("PRAGMA user_version=2")


def migrate(db: sqlite3.Connection) -> None:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version in (0, 1):
        _upgrade_v1(db)
        version = 2
    if version == 2:
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise ValueError("not a RiemannDB database")
        db.execute(
            "ALTER TABLE memories ADD COLUMN stage INTEGER NOT NULL DEFAULT 0 CHECK(stage BETWEEN 0 AND 3)"
        )
        db.execute("UPDATE memories SET stage=2 WHERE cold=1")
        db.execute("CREATE INDEX by_stage ON memories(stage,touched)")
        db.execute("""CREATE TABLE graph_cache(
            space TEXT PRIMARY KEY REFERENCES spaces(name), cutoff INTEGER NOT NULL,
            nodes INTEGER NOT NULL, digest BLOB NOT NULL) WITHOUT ROWID""")
        db.execute("""CREATE TABLE graph_chunks(
            space TEXT REFERENCES graph_cache(space) ON DELETE CASCADE,
            seq INTEGER NOT NULL, links BLOB NOT NULL, PRIMARY KEY(space,seq)) WITHOUT ROWID""")
        db.execute("PRAGMA user_version=3")
        version = 3
    if version == 3:
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise ValueError("not a RiemannDB database")
        for statement in UPGRADE_V4:
            db.execute(statement)
        db.execute("PRAGMA user_version=4")
        version = 4
    if version == 4:
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise ValueError("not a RiemannDB database")
        db.execute(
            "CREATE TABLE redactions (digest BLOB PRIMARY KEY, observed REAL NOT NULL) WITHOUT ROWID"
        )
        db.execute("CREATE INDEX evidence_parent ON evidence(parent)")
        db.execute("CREATE INDEX claims_by_subject ON claims(subject, attribute)")
        db.execute("PRAGMA user_version=5")
        version = 5
    if version == 5:
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise ValueError("not a RiemannDB database")
        for statement in UPGRADE_V6:
            db.execute(statement)
        db.execute("PRAGMA user_version=6")
        version = 6
    if version == 6:
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise ValueError("not a RiemannDB database")
        for statement in UPGRADE_V7:
            db.execute(statement)
        db.execute("PRAGMA user_version=7")


# An offline receiver may have seen only a previous head. Withdrawing just
# the latest ID would leave the older value current there. Keep local history
# but append fresh withdrawal sequences for every earlier published version.
_WITHDRAW_STALE = """INSERT OR REPLACE INTO outbox(local_id,removed)
    SELECT o.local_id,1 FROM outbox o JOIN memories m ON m.id=o.local_id
    WHERE o.removed=0 AND m.fact IN (SELECT fact FROM tombstones)
    UNION ALL
    SELECT o.local_id,1 FROM outbox o JOIN memories m ON m.id=o.local_id
    JOIN claims c ON c.id=m.id JOIN claim_heads h ON h.subject=c.subject
    AND h.attribute=c.attribute AND h.source=m.source
    WHERE o.removed=0 AND h.head IS NULL"""

UPGRADE_V7 = [
    _WITHDRAW_STALE,
    """CREATE TRIGGER withdraw_fact BEFORE DELETE ON memories
       WHEN old.active=1 AND old.fact IS NOT NULL BEGIN
        INSERT OR REPLACE INTO outbox(local_id,removed)
        SELECT o.local_id,1 FROM memories m JOIN outbox o ON o.local_id=m.id
        WHERE m.fact=old.fact AND m.id!=old.id AND o.removed=0;
    END""",
    """CREATE TRIGGER withdraw_claim BEFORE DELETE ON memories
       WHEN EXISTS(SELECT 1 FROM claim_heads WHERE head=old.id) BEGIN
        INSERT OR REPLACE INTO outbox(local_id,removed)
        SELECT o.local_id,1 FROM claim_heads h JOIN claims c
        ON c.subject=h.subject AND c.attribute=h.attribute
        JOIN memories m ON m.id=c.id AND m.source=h.source
        JOIN outbox o ON o.local_id=m.id
        WHERE h.head=old.id AND m.id!=old.id AND o.removed=0;
    END""",
]


# Only explicitly shared rows enter the outbox. A deletion replaces its entry
# with a later content-free marker, including deletes by TTL and eviction.
UPGRADE_V6 = [
    "ALTER TABLE config ADD COLUMN replica TEXT",
    "UPDATE config SET replica=lower(hex(randomblob(16)))",
    """CREATE TABLE outbox (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, local_id INTEGER NOT NULL UNIQUE,
        removed INTEGER NOT NULL DEFAULT 0 CHECK(removed IN (0,1))
    )""",
    """CREATE TRIGGER retract AFTER DELETE ON memories
       WHEN EXISTS (SELECT 1 FROM outbox WHERE local_id=old.id) BEGIN
        DELETE FROM outbox WHERE local_id=old.id;
        INSERT INTO outbox(local_id,removed) VALUES(old.id,1);
    END""",
    """CREATE TABLE sync_progress (
        peer TEXT PRIMARY KEY, cursor INTEGER NOT NULL CHECK(cursor >= 0)
    ) WITHOUT ROWID""",
    """CREATE TABLE origins (
        local_id INTEGER PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
        peer TEXT NOT NULL REFERENCES sync_progress(peer), remote_id INTEGER NOT NULL,
        UNIQUE(peer,remote_id)
    )""",
]


# Preserve source-specific watermarks after deletion. Evidence IDs deliberately
# survive removal of a parent so a derived claim fails closed on the next read.
UPGRADE_V4 = [
    "ALTER TABLE memories ADD COLUMN source TEXT",
    """CREATE TABLE source_trust (
        source TEXT PRIMARY KEY, trust REAL NOT NULL CHECK(trust BETWEEN 0 AND 1)
    ) WITHOUT ROWID""",
    """CREATE TABLE claims (
        id INTEGER PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
        subject TEXT NOT NULL, attribute TEXT NOT NULL, value TEXT NOT NULL,
        valid_until REAL
    )""",
    """CREATE TABLE claim_heads (
        subject TEXT NOT NULL, attribute TEXT NOT NULL, source TEXT NOT NULL,
        observed REAL NOT NULL, confidence REAL NOT NULL,
        head INTEGER REFERENCES memories(id) ON DELETE SET NULL,
        PRIMARY KEY(subject, attribute, source)
    ) WITHOUT ROWID""",
    "CREATE INDEX claim_head_id ON claim_heads(head)",
    """CREATE TABLE evidence (
        child INTEGER REFERENCES claims(id) ON DELETE CASCADE,
        parent INTEGER NOT NULL CHECK(parent > 0 AND parent < child),
        PRIMARY KEY(child, parent)
    ) WITHOUT ROWID""",
]


def install_tracking(db: sqlite3.Connection) -> None:
    """Add content checks and withdrawal tracking to writable format 7 files."""
    from . import events

    # Track only an opaque identity and time for deleted, shared fact heads.
    # Indexing live rows lets an offline withdrawal invalidate a competing
    # publisher's older observation without scanning the entire database.
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fact_versions'"
    ).fetchone():
        db.execute("""CREATE TABLE fact_versions (
            id INTEGER PRIMARY KEY, digest BLOB NOT NULL, observed REAL NOT NULL)""")
        db.execute("CREATE INDEX fact_digest ON fact_versions(digest,observed)")
        db.executemany(
            "INSERT INTO fact_versions VALUES(?,?,?)",
            (
                (key, events.digest(("fact", fact)), observed)
                for key, fact, observed in db.execute(
                    "SELECT id,fact,observed FROM memories WHERE fact IS NOT NULL"
                )
            ),
        )
    db.execute("""CREATE TABLE IF NOT EXISTS fact_withdrawals (
        digest BLOB PRIMARY KEY, observed REAL NOT NULL) WITHOUT ROWID""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS forget_fact_version BEFORE DELETE ON memories
        WHEN old.fact IS NOT NULL AND (old.active=0 OR NOT EXISTS (
            SELECT 1 FROM outbox WHERE local_id=old.id AND removed=0)) BEGIN
        DELETE FROM fact_versions WHERE id=old.id;
    END""")
    # Preserve a peer's ability to withdraw derivatives, even after local TTL,
    # explicit forgetting or eviction breaks one or more evidence edges. Move
    # just the opaque references to surviving children, never the original data.
    db.execute("""CREATE TABLE IF NOT EXISTS content_checks (
        id INTEGER PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
        digest BLOB NOT NULL CHECK(length(digest)=32))""")
    db.execute("""CREATE TABLE IF NOT EXISTS withdrawal_links (
        child INTEGER NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
        peer TEXT NOT NULL REFERENCES sync_progress(peer),
        remote_id INTEGER NOT NULL, PRIMARY KEY(child,peer,remote_id)
    ) WITHOUT ROWID""")
    db.execute("""CREATE INDEX IF NOT EXISTS by_withdrawal
                  ON withdrawal_links(peer,remote_id)""")
    # Keep the missing parent edge so trace() still rejects broken evidence.
    # Also link each surviving child to the previous generation so a later
    # purge can reach it, regardless of the order intermediate claims vanish.
    db.execute("""CREATE TRIGGER IF NOT EXISTS preserve_local_ancestry BEFORE DELETE ON memories
        WHEN EXISTS(SELECT 1 FROM evidence WHERE parent=old.id) BEGIN
            INSERT OR IGNORE INTO evidence(child,parent)
            SELECT next.child,prev.parent FROM evidence next JOIN evidence prev
            ON prev.child=old.id WHERE next.parent=old.id;
        END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS preserve_withdrawals BEFORE DELETE ON memories
        WHEN EXISTS(SELECT 1 FROM evidence WHERE parent=old.id) BEGIN
            INSERT OR IGNORE INTO withdrawal_links
            WITH RECURSIVE ancestors(id) AS (
                VALUES(old.id) UNION SELECT parent FROM evidence JOIN ancestors ON child=id
            ), links(peer,remote_id) AS (
                SELECT peer,remote_id FROM origins JOIN ancestors ON local_id=id
                UNION SELECT peer,remote_id FROM withdrawal_links JOIN ancestors ON child=id
            )
            SELECT e.child,l.peer,l.remote_id FROM evidence e CROSS JOIN links l
            WHERE e.parent=old.id;
        END""")


def verify_format(db: sqlite3.Connection) -> None:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != VERSION:
        raise ValueError(f"unsupported schema version: {version}")
    if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
        raise ValueError("not a RiemannDB database")
