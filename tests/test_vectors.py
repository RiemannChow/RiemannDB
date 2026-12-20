import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from riemanndb import MemoryDB, Policy, retrieval


class BackendTests(unittest.TestCase):
    @unittest.skipUnless(retrieval._native, "requires Rust")
    def test_bounded_incremental_index_leaves_snapshot_unchanged(self):
        with MemoryDB(":memory:", backend="rust") as db:
            db.remember("a", vector=[1, 0])
            db.build_vector_index(persist=True)
            before = db.resource_usage()["index_reserved_bytes"]
            db.remember("b", vector=[0, 1])
            db.remember("c", vector=[-1, 0])
            self.assertEqual(db.extend_vector_index(batch=1), 1)
            self.assertGreater(db.resource_usage()["index_reserved_bytes"], before)
            self.assertEqual(db.search(vector=[-1, 0], approximate=True, limit=1)[0].text, "c")
            self.assertEqual(db.extend_vector_index(), 1)
            self.assertEqual(db.extend_vector_index(), 0)
            self.assertEqual(db.load_vector_index(), 1)
            self.assertEqual(db.extend_vector_index(), 2)

    def test_optional_backend(self):
        with patch.object(retrieval, "_native", None):
            with MemoryDB(":memory:") as db:
                self.assertEqual(db.backend, "python")
                db.remember("a", vector=[1, 0])
                self.assertEqual(db.search(vector=[0, 1])[0].similarity, 0)
                with self.assertRaisesRegex(RuntimeError, "Rust"):
                    db.build_vector_index()
            with self.assertRaisesRegex(RuntimeError, "riemanndb-native"):
                MemoryDB(":memory:", backend="rust")
        with self.assertRaises(ValueError):
            MemoryDB(":memory:", backend="other")

    def test_invalid_plans(self):
        with MemoryDB(":memory:") as db:
            with self.assertRaises(ValueError):
                db.search(approximate=True)
            with self.assertRaises(RuntimeError):
                db.search(approximate=True, vector=[1])
            for ef in (0, 769, 2.5, True):
                with self.assertRaises(ValueError):
                    db.search(ef_search=ef)

    def test_large_top_k_and_ties(self):
        with MemoryDB(":memory:", clock=lambda: 1) as db:
            for _ in range(300):
                db.remember("same", vector=[1, 0])
            self.assertEqual(
                [m.id for m in db.search(vector=[1, 0], limit=300, reinforce=False)],
                list(range(300, 0, -1)),
            )


@unittest.skipUnless(retrieval.select_backend("auto"), "requires optional Rust wheel")
class RustSearchTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.db = MemoryDB(
            ":memory:",
            backend="rust",
            clock=lambda: self.now,
            policy=Policy(cold_after_s=50, half_life_s=100),
        )
        self.addCleanup(self.db.close)
        self.random = random.Random(20)

    def vector(self, dim=24):
        return [self.random.uniform(-1, 1) for _ in range(dim)]

    def test_mixed_precision_and_combined_scoring(self):
        db = self.db
        for i in range(320):
            if i == 160:
                self.now += 51
            db.remember("test", vector=self.vector(35), importance=self.random.random())
        self.assertEqual(db.stats()["cold"], 160)
        with tempfile.TemporaryDirectory() as tmp:
            path = db.backup(Path(tmp) / "snapshot.db")
            with MemoryDB(path, backend="python", clock=lambda: self.now) as baseline:
                q = self.vector(35)
                rust = db.search(vector=q, limit=320, reinforce=False)
                python = baseline.search(vector=q, limit=320, reinforce=False)
                self.assertEqual([m.id for m in rust], [m.id for m in python])
                for a, b in zip(rust, python):
                    self.assertAlmostEqual(a.similarity, b.similarity, places=12)
                    self.assertAlmostEqual(a.score, b.score, places=12)
        self.assertEqual(db.build_vector_index(), 320)
        self.assertEqual(len(db.search(vector=q, approximate=True, ef_search=64)), 10)

    def test_seeded_recall_and_reinforcement(self):
        db = self.db
        for _ in range(800):
            db.remember("t", vector=self.vector())
        self.assertEqual(db.build_vector_index(), 800)
        matches = 0
        for _ in range(16):
            q = self.vector()
            exact = db.search(vector=q, reinforce=False)
            approx = db.search(vector=q, approximate=True, ef_search=128, reinforce=False)
            matches += len({m.id for m in exact} & {m.id for m in approx})
        self.assertGreaterEqual(matches, 152)
        winners = db.search(vector=q, approximate=True, limit=4)
        self.assertEqual(sum(m.hits for m in db.search(limit=1000, reinforce=False)), 4)
        self.assertTrue(all(db.get(m.id).hits == 1 for m in winners))

    def test_filters_refill_and_visibility(self):
        db = self.db
        for _ in range(160):
            db.remember("a", vector=[1, 0], observed_at=1)
        key = db.remember(
            "needle",
            vector=[-1, 0],
            position=(1, 0, 0),
            observed_at=2,
            modality="audio",
            episode="e",
            space="default",
            fact="f",
            pinned=True,
        )
        db.remember("needle", vector=[1, 0], space="other", position=(1, 0, 0), observed_at=2)
        self.assertEqual(db.build_vector_index(), 161)
        with self.assertRaises(ValueError):
            db.build_vector_index("unknown")
        with self.assertRaises(RuntimeError):
            db.search(vector=[1, 0], space="other", approximate=True)
        # The only matching point is outside the unfiltered cosine shortlist.
        opts = {
            "vector": [1, 0],
            "approximate": True,
            "ef_search": 8,
            "limit": 1,
            "reinforce": False,
        }
        hits = db.search(
            "needle",
            since=2,
            until=2,
            modality="audio",
            episode="e",
            near=(0, 0, 0),
            radius=1,
            **opts,
        )
        self.assertEqual([m.id for m in hits], [key])
        db.remember("new", fact="f", observed_at=3)
        self.assertFalse(db.search(fact="f", **opts))
        self.assertEqual(db.search(fact="f", history=True, **opts)[0].id, key)
        self.now += 1000
        self.assertEqual([m.id for m in db.search(history=True, **opts)], [key])
        self.assertFalse(db.search(**opts))
        db.forget(key)
        self.assertFalse(db.search(history=True, **opts))

    def test_cross_connection_delta_and_removal(self):
        # Build in memory, then open the snapshot from two independent connections.
        for _ in range(150):
            self.db.remember("x", vector=self.vector())
        with tempfile.TemporaryDirectory() as tmp:
            path = self.db.backup(Path(tmp) / "vectors.db")
            with (
                MemoryDB(path, clock=lambda: 100) as reader,
                MemoryDB(path, clock=lambda: 100) as writer,
            ):
                self.assertEqual(reader.build_vector_index(), 150)
                q = self.vector()
                best = reader.search(vector=q, approximate=True, ef_search=64, limit=1)[0].id
                writer.forget(best)
                added = writer.remember("new", vector=q, importance=1)
                hits = reader.search(vector=q, approximate=True, ef_search=64)
                self.assertEqual(hits[0].id, added)
                self.assertNotIn(best, [m.id for m in hits])
                self.assertEqual(reader.build_vector_index(), 150)
                self.assertTrue(reader.drop_vector_index())
                self.assertFalse(reader.drop_vector_index())
                with self.assertRaises(RuntimeError):
                    reader.search(vector=q, approximate=True, ef_search=64)
                self.assertEqual(reader.search(vector=q)[0].id, added)
