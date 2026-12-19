"""Optional SQLCipher storage and file-backed profile isolation."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
from pathlib import Path


class EncryptionError(RuntimeError):
    """Encrypted storage could not be initialized. Never retry as plaintext."""


def _driver():
    try:
        from sqlcipher3 import dbapi2
    except ImportError as exc:
        raise EncryptionError("install riemanndb[encryption] for encrypted storage") from exc
    return dbapi2


def raw_key(key: bytes) -> str:
    if type(key) is not bytes or len(key) != 32:
        raise ValueError("supply a 32-byte random key")
    return "x'" + key.hex() + "'"


def profile_path(root: str | Path, profile: str, *, read_only: bool) -> Path:
    """Resolve an opaque name within a directory owned by this OS account."""
    directory = Path(root)
    if not read_only:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise PermissionError("profile root must be a real directory")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise PermissionError("use an owner-only profile directory (0700)")
    path = directory / (hashlib.sha256(profile.encode()).hexdigest() + ".db")
    if path.is_symlink():
        raise PermissionError("refusing a profile symlink")
    if path.exists():
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError("use a dedicated profile file")
        if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise PermissionError("use an owner-only profile file (0600)")
    return path


def connect(path, *, key=None, read_only=False, export_source=False):
    """Open with the correct DB-API driver before executing any schema queries."""
    if type(read_only) is not bool:
        raise TypeError("read_only must be a bool")
    if key is not None:
        raw_key(key)
    driver = _driver() if key is not None or export_source else sqlite3
    name = os.fspath(path)
    if read_only:
        if name in ("", ":memory:"):
            raise ValueError("read-only access requires an existing file")
        name = Path(name).resolve(strict=True).as_uri() + "?mode=ro"
    elif key is not None:
        if name in ("", ":memory:"):
            raise ValueError("encryption requires a database file")
        try:
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    db = driver.connect(name, timeout=5, isolation_level=None, uri=read_only)
    try:
        db.row_factory = driver.Row
        if key is not None:
            if not hasattr(db, "set_key"):
                raise EncryptionError("SQLCipher driver lacks set_key")
            db.set_key(raw_key(key))
            if not db.execute("PRAGMA cipher_version").fetchone():
                raise EncryptionError("SQLCipher unavailable")
            try:
                db.execute("SELECT count(*) FROM sqlite_master").fetchone()
            except driver.DatabaseError:
                raise EncryptionError("cannot open encrypted database with this key") from None
        if driver is not sqlite3:
            if export_source and not db.execute("PRAGMA cipher_version").fetchone():
                raise EncryptionError("SQLCipher unavailable")
            db.execute("PRAGMA temp_store=MEMORY")
        if read_only:
            db.execute("PRAGMA query_only=ON")
        return db
    except BaseException:
        db.close()
        raise


def export(source, stage, key):
    """Copy a plaintext file into a fresh SQLCipher database, including virtual tables."""
    path = source.execute("PRAGMA database_list").fetchone()[2]
    if not path:
        raise ValueError("encrypted export of plaintext requires a file-backed database")
    # ATTACH needs a separate connection with the SQLCipher extension loaded.
    db = connect(path, read_only=True, export_source=True)
    try:
        db.execute("PRAGMA query_only=OFF")  # main remains opened with mode=ro
        db.execute("ATTACH DATABASE ? AS sealed KEY ?", (str(stage), raw_key(key)))
        db.execute("BEGIN")
        db.execute("SELECT sqlcipher_export('sealed')").fetchone()
        for pragma in ("user_version", "application_id"):
            value = db.execute(f"PRAGMA main.{pragma}").fetchone()[0]
            db.execute(f"PRAGMA sealed.{pragma}={int(value)}")
        db.commit()
    finally:
        db.close()


def purge(db, key):
    """Remove the record and every dependent claim in the caller's transaction."""
    count = erase(db, [key])
    if count:
        finish_purge(db)
    return count


def erase(db, keys):
    """Erase a set of roots and descendants. The caller must finish the purge."""
    if not keys:
        return 0

    db.execute("PRAGMA secure_delete=ON")
    db.execute("CREATE TEMP TABLE erasing (id INTEGER PRIMARY KEY)")
    db.executemany(
        """INSERT OR IGNORE INTO erasing
        WITH RECURSIVE tree(id) AS (
            VALUES (?) UNION SELECT child FROM evidence JOIN tree ON parent=tree.id
        ) SELECT id FROM tree""",
        ((key,) for key in keys),
    )
    db.execute("DELETE FROM memories WHERE id IN (SELECT id FROM erasing)")
    count = db.execute("SELECT changes()").fetchone()[0]
    db.execute("DROP TABLE erasing")
    return count


def finish_purge(db):
    """Redact unused watermarks and rebuild derived indexes once per transaction."""
    from . import events, recovery

    # Replace unused plaintext watermarks without letting late events become current.
    for fact, observed in db.execute("""SELECT fact,observed FROM tombstones t
            WHERE NOT EXISTS (SELECT 1 FROM memories m WHERE m.fact=t.fact)""").fetchall():
        db.execute(
            "INSERT INTO redactions VALUES(?,?)", (events.digest(("fact", fact)), observed)
        )
        db.execute("DELETE FROM tombstones WHERE fact=?", (fact,))
    for (
        subject,
        attr,
        source,
        observed,
    ) in db.execute("""SELECT subject,attribute,source,observed
            FROM claim_heads h WHERE head IS NULL AND NOT EXISTS (
              SELECT 1 FROM claims c JOIN memories m ON m.id=c.id
              WHERE c.subject=h.subject AND c.attribute=h.attribute AND m.source=h.source)""").fetchall():
        marker = events.digest(("claim", subject, attr, source))
        db.execute("INSERT INTO redactions VALUES(?,?)", (marker, observed))
        db.execute(
            "DELETE FROM claim_heads WHERE subject=? AND attribute=? AND source=?",
            (subject, attr, source),
        )
    db.execute("DELETE FROM graph_cache")
    # FTS5 shadow tables can retain deleted terms even with secure_delete.
    recovery.rebuild(db)
