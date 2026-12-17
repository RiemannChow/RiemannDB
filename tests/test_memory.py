import math
import random
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from riemanndb import CapacityError, MemoryDB, Policy


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = Path(self.temp.name) / "robot.db"

    def open(self, **options):
        db = MemoryDB(self.file, clock=lambda: self.now, **options)
        self.addCleanup(db.close)
        return db

    def test_reopen_multimodal(self):
        db = self.open()
        key = db.remember(
            "门口有一串钥匙",
            modality="image",
            payload=b"\x00\xff",
            metadata={"camera": "前置"},
            vector=[1, 2],
            episode="arrival",
        )
        db.remember("钥匙碰撞声", modality="audio", vector=[1, 0], episode="arrival")
        db.close()
        db = self.open()
        self.assertEqual(db.read_payload(key), b"\x00\xff")
        self.assertEqual(db.get(key).metadata["camera"], "前置")
        self.assertEqual(len(db.search("钥匙", episode="arrival")), 2)
        self.assertEqual(db.search(vector=[0.1, 0.2])[0].id, key)
        self.assertEqual(db.search("钥匙", modality="audio")[0].modality, "audio")
        self.assertEqual(db.search(episode="other"), [])
        self.assertEqual(db.read_payload(db.remember("text")), b"")

    def test_literal_fts(self):
        db = self.open()
        key = db.remember('The "ＳＯＦＡ" is here')
        db.remember("Not here")
        self.assertEqual([m.id for m in db.search('"sofa"')], [key])
        self.assertFalse(db.search('sofa" OR "here'))
        self.assertFalse(db.search("sql; DROP TABLE memories --"))

    def test_space_separation(self):
        db = self.open()
        a = db.remember("a", vector=[2, 0], space="model1")
        db.remember("b", vector=[-2, 0], space="model1")
        db.remember("c", vector=[1, 0], space="model2")
        hits = db.search(vector=[100, 0], space="model1")
        self.assertEqual(hits[0].id, a)
        self.assertEqual([m.similarity for m in hits], [1, -1])
        self.assertEqual(db.search(vector=[1, 0], space="new"), [])
        with self.assertRaises(ValueError):
            db.search(vector=[1], space="model1")
        with self.assertRaises(ValueError):
            db.remember("bad", vector=[1], space="model2")
        self.assertEqual(db.stats()["records"], 3)

    def test_spatiotemporal_intersection(self):
        db = self.open()
        for pos, t, frame in [
            ((3, 4, 0), 10, "map"),
            ((0, 0, 5), 20, "map"),
            ((4, 4, 0), 15, "map"),
            ((0, 0, 0), 9, "map"),
            ((1, 0, 0), 13, "odom"),
            ((0, 0, 6), 11, "map"),
            (None, 12, "map"),
        ]:
            db.remember("keys", position=pos, observed_at=t, frame=frame, vector=[1, 2])
        hits = db.search("keys", near=(0, 0, 0), radius=5, since=10, until=20, vector=[2, 4])
        self.assertEqual([m.observed_at for m in hits], [20, 10])
        self.assertEqual(len(db.search(near=(1, 0, 0), radius=0, frame="odom")), 1)

    def test_rtree_matches_brute_force(self):
        db = self.open()
        rng = random.Random(14)

        def point():
            return tuple(rng.uniform(-10, 10) for _ in range(3))

        positions = {}
        for t in range(100):
            p = point()
            positions[db.remember("x", position=p, observed_at=t)] = (p, t)
        for _ in range(30):
            p, r = point(), rng.uniform(0, 20)
            result = db.search(near=p, radius=r, since=10, until=80, limit=100, reinforce=False)
            self.assertEqual(
                {m.id for m in result},
                {
                    k
                    for k, (v, t) in positions.items()
                    if math.dist(p, v) <= r and 10 <= t <= 80
                },
            )

    def test_conflicts_and_late_data(self):
        db = self.open()
        for t, c, text in [
            (11, 1, "old"),
            (12, 0.8, "new"),
            (10, 1, "late"),
            (12, 0.5, "weak"),
            (12, 0.9, "strong"),
            (12, 0.9, "tie"),
        ]:
            db.remember(text, observed_at=t, confidence=c, fact="cup.place")
        self.assertEqual([m.text for m in db.search()], ["tie"])
        history = db.search(fact="cup.place", history=True)
        self.assertEqual(len(history), 6)
        self.assertEqual(sum(m.current for m in history), 1)
        db.forget(db.search()[0].id)
        self.assertFalse(db.search())
        self.assertEqual(len(db.search(history=True)), 5)

    def test_concurrent_writers(self):
        db = self.open()

        def insert(t):
            with MemoryDB(self.file, clock=lambda: self.now) as other:
                other.remember(str(t), fact="loc", observed_at=t)

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(insert, range(20)))
        self.assertEqual([m.text for m in db.search()], ["19"])
        self.assertEqual(db.stats()["records"], 20)

    def test_decay_and_reinforcement(self):
        db = self.open(policy=Policy(half_life_s=10, forget_below=0.05))
        a = db.remember("first", importance=0, confidence=0)
        b = db.remember("second", importance=0, confidence=0)
        c = db.remember("permanent", pinned=True)
        self.now += 9
        db.search("first", reinforce=False)
        db.search("second")
        self.assertEqual(db.get(b).hits, 1)
        self.assertGreater(db.get(b).strength, db.get(a).strength)
        self.now += 2
        self.assertIsNone(db.get(a))
        self.assertFalse(db.search("first"))
        with self.assertRaises(KeyError):
            db.read_payload(a)
        self.assertEqual(db.maintain()["expired"], 1)
        self.assertEqual(db.stats()["records"], 2)
        self.now += 200
        db.remember("trigger")
        self.assertIsNotNone(db.get(c))
        self.assertEqual(db.stats()["records"], 2)

    def test_compression_and_restart(self):
        db = self.open(policy=Policy(cold_after_s=10))
        raw = b"xyz" * 4096
        v = [0.3, 0.01, -0.7, 0.8] * 64
        key = db.remember("sound", vector=v, payload=raw)
        before = db.stats()["used_bytes"]
        self.now += 10
        report = db.maintain()
        self.assertEqual(report["cooled"], 1)
        self.assertEqual(db.maintain()["cooled"], 0)
        db.close()
        db = self.open()
        self.assertEqual(db.policy.cold_after_s, 10)
        self.assertEqual(db.read_payload(key), raw)
        self.assertEqual(db.stats()["used_bytes"], before - report["saved_bytes"])
        self.assertLess(db.stats()["used_bytes"], before / 4)
        self.assertTrue(db.get(key).cold)
        self.assertGreater(db.search(vector=v)[0].similarity, 0.999)
        with self.assertRaises(ValueError):
            self.open(policy=Policy())

    def test_compress_before_evict(self):
        db = self.open(policy=Policy(budget_bytes=400))
        db.remember("a")
        db.remember("b", payload=b"x" * 10000)
        self.assertEqual(db.stats()["records"], 2)
        self.assertLessEqual(db.stats()["used_bytes"], 400)

    def test_pressure_and_delete_indexes(self):
        db = self.open(policy=Policy(budget_bytes=330))
        lost = db.remember("weak", importance=0, position=(1, 2, 3), payload=b"raw")
        db.remember("strong", importance=1)
        db.remember("medium", importance=0.5)
        self.assertIsNone(db.get(lost))
        self.assertFalse(db.search("weak"))
        self.assertFalse(db.search(near=(1, 2, 3), radius=1))
        self.assertEqual(db.stats()["records"], 2)
        with closing(sqlite3.connect(self.file)) as sql:
            for table in ("points", "media"):
                self.assertEqual(sql.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(sql.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_pressure_rolls_back_entire_transaction(self):
        db = self.open(policy=Policy(budget_bytes=250))
        key = db.remember("home", pinned=True, fact="position", vector=[0, 1])
        before = db.stats()
        for pinned in (False, True):
            with self.assertRaises(CapacityError):
                db.remember("away", pinned=pinned, fact="position")
            self.assertEqual(db.stats(), before)
            self.assertTrue(db.get(key).current)
            self.assertFalse(db.search("away", history=True))
        self.assertTrue(db.forget(key))
        self.assertFalse(db.forget(key))
        self.assertEqual(db.stats()["used_bytes"], 0)

    def test_invalid_input(self):
        db = self.open()
        for params in (
            {"position": (0, 1)},
            {"vector": [0, 0]},
            {"confidence": 1.5},
            {"importance": math.nan},
            {"metadata": {"v": math.inf}},
            {"observed_at": -math.inf},
            {"vector": [1, math.nan]},
            {"fact": " "},
        ):
            with self.assertRaises(ValueError):
                db.remember("bad", **params)
        for params in (
            {"since": 2, "until": 1},
            {"limit": 0},
            {"near": (1, 2, 3)},
            {"near": (0, 0, 0), "radius": -1},
            {"vector": []},
        ):
            with self.assertRaises(ValueError):
                db.search(**params)
        self.assertEqual(db.stats()["records"], 0)

    def test_existing_sqlite_protected(self):
        with closing(sqlite3.connect(self.file)) as sql:
            sql.execute("CREATE TABLE other (id INTEGER)")
        with self.assertRaises(ValueError):
            self.open()

    def test_compact_preserves_ids_and_indexes(self):
        db = self.open()
        first = db.remember("first", payload=b"1" * 200000)
        second = db.remember("second", position=(0, 0, 0), payload=b"important")
        db.forget(first)
        old_size = self.file.stat().st_size
        db.compact()
        self.assertLess(self.file.stat().st_size, old_size)
        self.assertEqual(db.read_payload(second), b"important")
        self.assertEqual(db.search("second", near=(0, 0, 0), radius=0)[0].id, second)
