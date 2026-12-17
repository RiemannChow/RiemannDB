"""Schema v1. Embeddings, R-tree and FTS entries share the observation rowid."""

VERSION = 1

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
