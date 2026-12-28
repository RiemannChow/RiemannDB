import tempfile
import unittest
from pathlib import Path

from riemanndb import MemoryDB, Policy


class ScanBufferTests(unittest.TestCase):
    def test_invalidation(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "data.db"
            t = [100]
            with MemoryDB(path, clock=lambda: t[0], policy=Policy(half_life_s=1)) as db:
                a = db.remember("one", vector=[1, 0])

                def ids():
                    return db.search_ids(vector=[1, 0])

                self.assertEqual(ids(), [a])
                with MemoryDB(path, clock=lambda: t[0]) as other:
                    b = other.remember("two", vector=[0, 1])
                self.assertEqual(ids(), [a, b])
                db.forget(a)
                self.assertEqual(ids(), [b])
                t[0] += 100
                self.assertEqual(ids(), [])
                t[0] = 100
                self.assertEqual(ids(), [b])

    def test_episodes_are_isolated(self):
        with MemoryDB(":memory:") as db:
            a = db.remember("a", episode="a", vector=[1, 0])
            b = db.remember("b", episode="b", vector=[0, 1])
            for episode, expected in [("a", [a]), ("b", [b]), ("gone", [])]:
                self.assertEqual(db.search_ids(vector=[1, 0], episode=episode), expected)

    def test_repeated_full_results_and_tail(self):
        with MemoryDB(":memory:", clock=lambda: 100) as db:
            if db.backend != "rust":
                self.skipTest("requires Rust")
            db.remember_many(
                [{"text": "x", "vector": [1, i], "episode": "a"} for i in range(100)]
            )
            db.build_vector_index()
            newest = db.remember("newest", vector=[-1, 0], metadata={"list": [1]}, episode="a")
            for episode in (None, "a"):
                for _ in range(4):
                    options = {
                        "vector": [-1, 0],
                        "approximate": True,
                        "episode": episode,
                        "ef_search": 32,
                    }
                    hits = db.search(**options, reinforce=False)
                    self.assertEqual(hits[0].id, newest)
                    self.assertEqual(hits[0].metadata, {"list": [1]})
                    hits[0].metadata["list"].append(2)
                    self.assertEqual([h.id for h in hits], db.search_ids(**options))

    def test_warm_ann_ids_recheck_snapshot(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "ann.db"
            t = [100]
            with MemoryDB(path, clock=lambda: t[0], policy=Policy(half_life_s=1)) as db:
                if db.backend != "rust":
                    self.skipTest("requires Rust")
                db.remember_many([{"text": "row", "vector": [1, i]} for i in range(80)])
                db.build_vector_index()

                def check():
                    opts = {"vector": [1, 0], "approximate": True, "ef_search": 32}
                    expected = [m.id for m in db.search(**opts, reinforce=False)]
                    for _ in range(3):
                        self.assertEqual(db.search_ids(**opts), expected)
                    return expected

                first = check()[0]
                for vector in ([0, 0], [1], [float("nan"), 1]):
                    with self.assertRaises(ValueError):
                        db.search_ids(vector=vector, approximate=True)
                with MemoryDB(path, clock=lambda: t[0]) as other:
                    other.forget(first)
                    newest = other.remember("tail", vector=[1, 0])
                self.assertEqual(db.search_ids(vector=[1, 0], approximate=True)[0], newest)
                self.assertNotIn(first, check())
                db.forget(newest)
                self.assertNotIn(newest, check())
                t[0] += 100
                self.assertEqual(db.search_ids(vector=[1, 0], approximate=True), [])
                t[0] = 100
                self.assertTrue(check())

    def test_clustered_ann_matches_exact_and_handles_new_rows(self):
        with MemoryDB(":memory:", clock=lambda: 100) as db:
            if db.backend != "rust":
                self.skipTest("requires Rust")

            def vector(i):
                row = [0.0] * 64
                row[i % 8] = 1.0
                row[12] = i / 10000
                return row

            db.remember_many([{"text": "x", "vector": vector(i)} for i in range(2048)])
            q = vector(567)
            exact = db.search_ids(vector=q)
            db.build_vector_index()
            opts = {"vector": q, "approximate": True, "ef_search": 128}
            for _ in range(4):
                db.search_ids(**opts)
            self.assertEqual(db.search_ids(**opts), exact)
            self.assertEqual([m.id for m in db.search(**opts, reinforce=False)], exact)
            self.assertEqual(db.search_ids(vector=q), exact)
            newest = db.remember("tail", vector=q, importance=1)
            for _ in range(3):
                self.assertEqual(db.search_ids(**opts)[0], newest)
