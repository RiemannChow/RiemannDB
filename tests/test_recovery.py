"""Fault injection against real SQLite files, including abrupt process exit."""

import json
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from riemanndb import (
    CapacityError,
    EventConflictError,
    EventGoneError,
    IntegrityError,
    MemoryDB,
    Policy,
    schema,
)

CRASH_WRITER = """
import os, sys
from riemanndb import MemoryDB, retention

db = MemoryDB(sys.argv[1])
db._db.execute('PRAGMA cache_size=5')
if sys.argv[2]=='before':
    maintain = retention.maintain
    def crash(*args, **kw):
        maintain(*args, **kw)
        os._exit(71)
    retention.maintain = crash
db.remember('new', fact='where', event_id='frame', observed_at=20,
            payload=b'x'*500000, position=(2,2,2))
os._exit(72)
"""


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "robot.db"

    def test_retry_after_reopen_and_cooling(self):
        with MemoryDB(self.path, policy=Policy(cold_after_s=0)) as db:
            key = db.remember(
                "frame",
                event_id="42",
                source="a",
                payload=b"x" * 500,
                metadata={"a": 1, "b": 2},
                vector=[1, 0.1],
            )
            stats = db.stats()
        with MemoryDB(self.path) as db:
            self.assertEqual(
                key,
                db.remember(
                    "frame",
                    event_id="42",
                    source="a",
                    payload=b"x" * 500,
                    metadata={"b": 2, "a": 1},
                    vector=[1, 0.1],
                ),
            )
            self.assertEqual(stats, db.stats())
            with self.assertRaises(EventConflictError):
                db.remember("frame", event_id="42", source="a", payload=b"changed")
            self.assertNotEqual(key, db.remember("frame", source="b", event_id="42"))
            self.assertTrue(db.check_integrity())

    def test_retry_concurrent(self):
        def submit(_):
            with MemoryDB(self.path) as conn:
                return conn.remember("same", event_id="42")

        with ThreadPoolExecutor(4) as workers:
            keys = list(workers.map(submit, range(12)))
        self.assertEqual(len(set(keys)), 1)

    def test_fact_watermark_and_retry_window(self):
        now = 100
        with MemoryDB(self.path, policy=Policy(retry_window_s=50), clock=lambda: now) as db:
            key = db.remember("current", observed_at=80, fact="k", event_id="a")
            db.forget(key)
            with self.assertRaises(EventGoneError):
                db.remember("current", observed_at=80, fact="k", event_id="a")
            for t in (40, 80):
                db.remember("late", observed_at=t, fact="k")
            self.assertEqual(db.search(fact="k"), [])
            self.assertEqual(len(db.search(fact="k", history=True)), 2)
            now = 151
            db.remember("new", observed_at=81, fact="k", event_id="a")
            self.assertEqual(db.search(fact="k")[0].text, "new")
            self.assertTrue(db.check_integrity())

    def test_expiry_and_eviction_also_retire_heads(self):
        for cause in ("expiry", "eviction"):
            with self.subTest(cause=cause):
                time = [100]
                policy = Policy(budget_bytes=350, half_life_s=1)
                with MemoryDB(
                    ":memory:", policy=policy, clock=lambda clock=time: clock[0]
                ) as db:
                    db.remember("a", event_id="a", fact="k", observed_at=99, importance=0)
                    if cause == "expiry":
                        time[0] += 20
                    else:
                        db.remember("b", pinned=True, payload=bytes(range(80)))
                    db.maintain()
                    with self.assertRaises(EventGoneError):
                        db.remember("a", event_id="a", fact="k", observed_at=99, importance=0)
                    self.assertEqual(db.search(fact="k"), [])
                    self.assertEqual(
                        db._db.execute(
                            "SELECT observed FROM tombstones WHERE fact='k'"
                        ).fetchone()[0],
                        99,
                    )

    def test_rollback_does_not_consume_event_key(self):
        with MemoryDB(self.path, policy=Policy(budget_bytes=250)) as db:
            key = db.remember("old", pinned=True, fact="k", observed_at=5)
            with self.assertRaises(CapacityError):
                db.remember("new", fact="k", observed_at=6, event_id="new")
            self.assertTrue(db.get(key).current)
            db.forget(key)
            self.assertTrue(db.remember("new", fact="k", observed_at=6, event_id="new"))

    def test_snapshot_roundtrip(self):
        backup = self.root / "snapshot 1.db"
        restored = self.root / "restored.db"
        with MemoryDB(self.path, policy=Policy(cold_after_s=0)) as db:
            key = db.remember(
                "door",
                event_id="a",
                payload=b"abc" * 500,
                position=(1, 2, 3),
                vector=[1, 0],
                fact="where",
            )
            db.backup(backup)
            db.forget(key)
            with self.assertRaises(FileExistsError):
                db.backup(backup)
        with self.assertRaises(FileExistsError):
            MemoryDB.restore(backup, self.path)
        MemoryDB.restore(backup, restored)
        with MemoryDB(restored) as db:
            self.assertTrue(db.health_check()["ok"])
            self.assertTrue(db.check_integrity())
            self.assertEqual(db.read_payload(key), b"abc" * 500)
            self.assertEqual(
                db.search("door", near=(1, 2, 3), radius=0, vector=[1, 0])[0].id, key
            )
            self.assertEqual(
                db.remember(
                    "door",
                    event_id="a",
                    payload=b"abc" * 500,
                    position=(1, 2, 3),
                    vector=[1, 0],
                    fact="where",
                ),
                key,
            )

    def test_damage_detected_before_publication(self):
        destination = self.root / "copy.db"
        with MemoryDB(self.path) as db:
            key = db.remember("frame", payload=b"original")
            db._db.execute("UPDATE media SET payload=?", (b"damaged",))
            for fn in (
                lambda: db.read_payload(key),
                db.check_integrity,
                lambda: db.backup(destination),
            ):
                with self.assertRaises(IntegrityError):
                    fn()
        with self.assertRaises(IntegrityError):
            MemoryDB.restore(self.path, destination)
        self.assertFalse(destination.exists())
        self.assertEqual(list(self.root.glob(".riemanndb-*")), [])

    def test_repair_is_atomic(self):
        with MemoryDB(self.path) as db:
            key = db.remember("coffee", position=(1, 2, 3))
            db._db.execute("DELETE FROM words")
            db._db.execute("DELETE FROM points")
            with self.assertRaises(IntegrityError):
                db.check_integrity()
            with (
                patch("riemanndb.recovery.check", side_effect=RuntimeError("interrupted")),
                self.assertRaises(RuntimeError),
            ):
                db.rebuild_indexes()
            self.assertFalse(db.search("coffee"))
            db.rebuild_indexes()
            self.assertTrue(db.check_integrity())
            self.assertEqual(db.search("coffee", near=(1, 2, 3), radius=0)[0].id, key)
            self.assertTrue(db.forget(key))
            self.assertTrue(db.check_integrity())

    def test_interrupted_v1_upgrade(self):
        with closing(sqlite3.connect(self.path)) as sql:
            for statement in schema.SCHEMA:
                sql.execute(statement)
            saved = asdict(Policy())
            del saved["retry_window_s"]
            sql.execute("INSERT INTO config(id,policy) VALUES(1,?)", (json.dumps(saved),))
            sql.execute("""INSERT INTO memories
                (id,text,modality,observed,frame,metadata,active,confidence,importance,pinned,
                 touched,base,size) VALUES(1,'legacy','audio',1,'map','{}',1,1,1,0,1,1,200)""")
            sql.execute("INSERT INTO words(rowid,body) VALUES(1,'legacy')")
            sql.execute("INSERT INTO media VALUES(1,?,1)", (zlib.compress(b"audio"),))
            sql.execute("PRAGMA user_version=1")
            sql.commit()
            with (
                patch("riemanndb.schema.zlib.decompress", side_effect=RuntimeError("crash")),
                self.assertRaises(RuntimeError),
            ):
                MemoryDB(self.path)
            self.assertEqual(sql.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertNotIn(
                "digest", [r[1] for r in sql.execute("PRAGMA table_info(memories)")]
            )
        with MemoryDB(self.path) as db:
            self.assertEqual(db.read_payload(1), b"audio")
            self.assertTrue(db.check_integrity())
            self.assertEqual(db.health_check()["schema_version"], 7)

    def test_invalid_vectors_block_verification_and_snapshot_publication(self):
        cases = [(False, bytes(12)), (True, bytes(3))]
        cases += [
            (False, struct.pack("<3f", 1, value, 2)) for value in (float("nan"), float("inf"))
        ]
        for i, (cold, vector) in enumerate(cases):
            source = self.root / f"source-{i}"
            snapshot = self.root / "snapshot"
            with (
                self.subTest(i=i),
                MemoryDB(source, policy=Policy(cold_after_s=0 if cold else 100)) as db,
            ):
                db.remember("sample", vector=[1, 2, 3])
                db._db.execute("UPDATE memories SET vector=?", (vector,))
                with self.assertRaisesRegex(IntegrityError, "vector"):
                    db.check_integrity()
                with self.assertRaises(IntegrityError):
                    db.backup(snapshot)
                self.assertFalse(snapshot.exists())
            for copy in (MemoryDB.restore, MemoryDB.upgrade):
                with self.assertRaises(IntegrityError):
                    copy(source, snapshot)
                self.assertFalse(snapshot.exists())

    def test_sqlite_full(self):
        with MemoryDB(self.path) as db:
            db.remember("a", fact="k")
            pages = db._db.execute("PRAGMA page_count").fetchone()[0]
            db._db.execute(f"PRAGMA max_page_count={pages}")
            with self.assertRaisesRegex(sqlite3.OperationalError, "full"):
                db.remember("b", fact="k", payload=bytes(400000))
            self.assertEqual(db.search(fact="k")[0].text, "a")
            self.assertTrue(db.check_integrity())

    def test_process_crash_on_both_sides_of_commit(self):
        with MemoryDB(self.path) as db:
            db.remember("old", fact="where", observed_at=10, position=(1, 1, 1))
        for point, code, expected in (("before", 71, "old"), ("after", 72, "new")):
            child = subprocess.run(
                [sys.executable, "-c", CRASH_WRITER, str(self.path), point],
                timeout=30,
                check=False,
            )
            self.assertEqual(child.returncode, code)
            with MemoryDB(self.path) as db:
                self.assertTrue(db.check_integrity())
                self.assertEqual([m.text for m in db.search(fact="where")], [expected])
                if point == "after":
                    key = db.remember(
                        "new",
                        fact="where",
                        event_id="frame",
                        observed_at=20,
                        payload=b"x" * 500000,
                        position=(2, 2, 2),
                    )
                    self.assertEqual(db.read_payload(key), b"x" * 500000)
                    self.assertEqual(db.stats()["records"], 2)
