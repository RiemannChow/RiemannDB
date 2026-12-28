import unittest
from unittest.mock import patch

from riemanndb import MemoryDB, retrieval


class RankTests(unittest.TestCase):
    def test_no_hydration_or_reinforcement(self):
        with MemoryDB(":memory:", backend="python") as db:
            a = db.remember("blue", vector=[0, 1], fact="color")
            b = db.remember("red", vector=[1, 0], fact="color")
            with patch.object(MemoryDB, "_snapshot", side_effect=AssertionError):
                self.assertEqual(db.search_ids("blue"), [])
                self.assertEqual(db.search_ids("blue", history=True), [a])
                self.assertEqual(db.search_ids(vector=[1, 0]), [b])
                with self.assertRaises(TypeError):
                    db.search_ids(reinforce=True)
            self.assertEqual(db.get(b).hits, 0)

    @unittest.skipUnless(
        hasattr(retrieval._native, "rank_batch"), "new Rust extension required"
    )
    def test_rank_and_filters(self):
        with MemoryDB(":memory:", backend="rust", clock=lambda: 1800000000) as db:
            for i in range(300):
                db.remember(
                    "sample",
                    vector=[1, i % 7],
                    position=(i, 0, 0),
                    observed_at=i,
                    importance=(i % 5) / 5,
                    metadata={"i": i},
                )
            for kwargs in ({}, {"near": (8, 0, 0), "radius": 5}, {"limit": 180}):
                expected = db.search_ids(vector=[1, 2], **kwargs)
                with patch.object(retrieval._native, "rank_batch", None):
                    self.assertEqual(expected, db.search_ids(vector=[1, 2], **kwargs))
            db.build_vector_index()
            tail = db.remember("tail", vector=[1, 2], importance=1)
            self.assertEqual(db.search_ids("tail", vector=[1, 2], approximate=True), [tail])
            db.forget(tail)
            opts = {"vector": [1, 2], "approximate": True, "ef_search": 32}
            full = db.search(**opts, reinforce=False)
            self.assertEqual(db.search_ids(**opts), [r.id for r in full])
            self.assertTrue(all("i" in r.metadata for r in full))

    def test_jetson_sample(self):
        from benchmarks.jetson_power import sample

        self.assertEqual(sample("RAM 1200/7900MB VDD_IN 5160mW/5200mW"), (1200, 5160))
        self.assertEqual(sample("RAM 350/4000MB POM_5V_IN 1050/1000"), (350, 1050))
        with self.assertRaises(ValueError):
            sample("RAM 1200/7900MB")
