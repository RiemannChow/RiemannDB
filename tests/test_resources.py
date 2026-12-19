import random
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from riemanndb import (
    CapacityError,
    EventGoneError,
    MemoryDB,
    Policy,
    ResourceLimits,
    retrieval,
    schema,
)


class ResourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "robot.db"
        self.now = 0

    def test_limits_and_page_overflow(self):
        for invalid in (0, -1, True, 2.5):
            with self.assertRaises(ValueError):
                ResourceLimits(cache_bytes=invalid)
        limits = ResourceLimits(cache_bytes=1 << 20, database_bytes=2 << 20)
        with MemoryDB(self.path, limits=limits) as db:
            usage = db.resource_usage()
            self.assertEqual(usage["cache_target_bytes"], 1 << 20)
            self.assertEqual(usage["database_limit_bytes"], 2 << 20)
            with self.assertRaisesRegex(sqlite3.OperationalError, "full"):
                db.remember("frame", payload=bytes(3 << 20))
            self.assertEqual(db.stats()["records"], 0)
            self.assertTrue(db.check_integrity())
        with self.assertRaises(CapacityError):
            MemoryDB(self.path, limits=ResourceLimits(database_bytes=4096))

    def test_retry_guards_survive_page_pressure_until_window_expires(self):
        limits = ResourceLimits(database_bytes=512 * 1024)
        policy = Policy(budget_bytes=4096)
        self.now = 100
        with MemoryDB(":memory:", limits=limits, policy=policy, clock=lambda: self.now) as db:

            def frame(i):
                return db.remember("frame", source="cam", event_id=str(i))

            for i in range(6000):
                frame(i)
            gauges = db.metrics()["gauges"]
            self.assertEqual(gauges["retired_events"] + gauges["records"], 6000)
            self.assertEqual(
                gauges["page_headroom_bytes"],
                limits.database_bytes - gauges["page_bytes"] + gauges["freelist_bytes"],
            )
            self.assertGreater(gauges["page_limit_ratio"], 0.75)
            with self.assertRaises(CapacityError):
                for i in range(6000, 10000):
                    frame(i)
            self.assertEqual(
                db.metrics()["gauges"]["retired_events"] + db.stats()["records"], i
            )
            with self.assertRaises(EventGoneError):
                frame(0)
            self.now += policy.retry_window_s
            self.assertIsNotNone(frame(0))
            db.maintain()
            self.assertEqual(db.metrics()["gauges"]["retired_events"], 0)
            self.assertIsNotNone(frame(i))
            self.assertTrue(db.check_integrity())

    def test_stages_and_bounded_pass(self):
        policy = Policy(warm_after_s=10, cold_after_s=20, archive_after_s=30)
        raw = b"audio" * 3000
        with MemoryDB(self.path, policy=policy, clock=lambda: self.now) as db:
            keys = db.remember_many(
                {"text": "record", "vector": [1, 2], "payload": raw} for _ in range(4)
            )
            self.now = 10
            self.assertEqual(db.maintain(max_rows=2)["warmed"], 2)
            self.assertEqual(
                db.resource_usage()["tiers"], {"hot": 2, "warm": 2, "cold": 0, "archive": 0}
            )
            self.assertLess(db.get(keys[0]).size_bytes, db.get(keys[-1]).size_bytes)
            self.assertFalse(db.get(keys[0]).cold)
            self.now = 20
            self.assertEqual(db.maintain()["cooled"], 4)
            self.now = 30
            self.assertEqual(db.maintain()["archived"], 4)
            self.assertTrue(db.check_integrity())
        with MemoryDB(self.path, clock=lambda: 30) as db:
            self.assertEqual(db.get(keys[0]).tier, "archive")
            self.assertEqual(db.read_payload(keys[0]), raw)
            self.assertEqual(db.maintain()["archived"], 0)
            with self.assertRaises(ValueError):
                db.maintain(max_rows=0)

    def test_batch_is_atomic(self):
        with MemoryDB(":memory:", policy=Policy(budget_bytes=300)) as db:
            with self.assertRaises(ValueError):
                db.remember_many(
                    [{"text": "a", "vector": [1]}, {"text": "b", "vector": [1, 0]}]
                )
            with self.assertRaises(CapacityError):
                db.remember_many([{"text": str(i)} for i in range(3)])
            self.assertEqual(db.stats()["records"], 0)
            self.assertEqual(db.remember_many([{"text": "one", "event_id": "1"}] * 2), [1, 1])

    def test_background_lifecycle_and_error(self):
        with MemoryDB(":memory:") as db, self.assertRaises(ValueError):
            db.start_maintenance()
        with MemoryDB(self.path, policy=Policy(cold_after_s=10), clock=lambda: self.now) as db:
            key = db.remember("x", vector=[1])
            self.now = 11
            db.start_maintenance(interval_s=0.01, batch_size=1)
            with self.assertRaises(RuntimeError):
                db.start_maintenance()
            deadline = time.monotonic() + 5
            while not db.get(key).cold and time.monotonic() < deadline:
                time.sleep(0.01)
            db.stop_maintenance()
            self.assertTrue(db.get(key).cold)
            with patch.object(MemoryDB, "maintain", side_effect=ValueError("tick")) as tick:
                db.start_maintenance(interval_s=0.01)
                deadline = time.monotonic() + 5
                while not tick.called and time.monotonic() < deadline:
                    time.sleep(0.01)
                with self.assertRaisesRegex(RuntimeError, "background"):
                    db.stop_maintenance()
            db.start_maintenance(interval_s=3600)

    def test_legacy_snapshot_upgrades_copy_only(self):
        with closing(sqlite3.connect(self.path)) as sql:
            for statement in schema.SCHEMA:
                sql.execute(statement)
            sql.execute("INSERT INTO config(id,policy) VALUES(1,'{}')")
            schema._upgrade_v1(sql)
            sql.commit()
            target = MemoryDB.restore(self.path, self.path.with_name("copy.db"))
            self.assertEqual(sql.execute("PRAGMA user_version").fetchone()[0], 2)
        with MemoryDB(target) as db:
            self.assertTrue(db.check_integrity())
            self.assertEqual(db.resource_usage()["tiers"]["hot"], 0)

    @unittest.skipUnless(retrieval.select_backend("auto"), "requires Rust")
    def test_index_restart_delta_corruption_and_removal(self):
        rng = random.Random(2)

        def vec():
            return [rng.random() for _ in range(12)]

        q = vec()
        opts = {"vector": q, "approximate": True, "reinforce": False, "ef_search": 40}
        with MemoryDB(self.path) as db:
            db.remember_many({"text": "v", "vector": vec()} for _ in range(300))
            self.assertEqual(db.build_vector_index(persist=True), 300)
            want = [m.id for m in db.search(**opts)]
            db.backup(self.path.with_name("backup.db"))
        with MemoryDB(self.path, limits=ResourceLimits(index_bytes=100)) as db:
            for fn in (db.load_vector_index, db.build_vector_index):
                with self.assertRaises(CapacityError):
                    fn()
            self.assertEqual(len(db.search(vector=q, reinforce=False)), 10)
        with MemoryDB(self.path) as db:
            self.assertEqual(db.load_vector_index(), 300)
            self.assertEqual([m.id for m in db.search(**opts)], want)
            added = db.remember("new", vector=q, importance=1)
            db.drop_vector_index()
            self.assertEqual(db.load_vector_index(), 300)
            self.assertEqual(db.search(**opts)[0].id, added)
            db.forget(want[0])
            with self.assertRaises(ValueError):
                db.load_vector_index()
            self.assertNotIn(want[0], [m.id for m in db.search(**opts)])
            db.build_vector_index(persist=True)
            db._db.execute("UPDATE graph_chunks SET links=x'01' WHERE seq=0")
            with self.assertRaises(ValueError):
                db.load_vector_index()
            db.drop_vector_index(persistent=True)
            with self.assertRaises(LookupError):
                db.load_vector_index()
        with MemoryDB(self.path.with_name("backup.db")) as db:
            self.assertEqual(db.load_vector_index(), 300)
            self.assertEqual([m.id for m in db.search(**opts)], want)

    @unittest.skipUnless(retrieval.select_backend("auto"), "requires Rust")
    def test_quantization_invalidates_snapshot(self):
        with MemoryDB(":memory:", clock=lambda: self.now, policy=Policy(cold_after_s=1)) as db:
            db.remember("a", vector=[1, 2])
            db.build_vector_index(persist=True)
            self.now = 2
            db.maintain()
            with self.assertRaisesRegex(ValueError, "stale"):
                db.load_vector_index()
