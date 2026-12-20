import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from riemanndb import EventConflictError, EventGoneError, IntegrityError, MemoryDB, Policy


class IntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.db = MemoryDB(":memory:", clock=lambda: self.now)
        self.addCleanup(self.db.close)

    def claim(self, value, source, confidence, **options):
        return self.db.claim(
            "keys", "location", value, source=source, confidence=confidence, **options
        )

    def recall(self, **options):
        return self.db.recall(subject="keys", property="location", **options)

    def test_low_quality_late_contradiction_and_abstention(self):
        self.assertEqual(self.recall().status, "unknown")
        self.claim("table", "front", 0.99, observed_at=95)
        self.claim("sofa", "side", 0.31)
        result = self.recall(min_confidence=0.85)
        self.assertEqual((result.value, result.status), ("table", "probable"))
        self.assertEqual(result.conflicting_observations, 1)
        self.assertEqual(result.candidates[0].evidence, ())
        self.claim("drawer", "voice", 0.95)
        self.assertEqual(self.recall().status, "conflict")
        self.assertIsNone(self.recall().value)
        self.db.set_source_trust("front", 0.3)
        self.assertEqual(self.recall().value, "drawer")
        self.assertEqual(self.recall(min_confidence=0.98).status, "unknown")
        self.assertIsNone(self.recall(min_confidence=0.98).value)
        self.assertEqual(self.db.recall("cup", "location").status, "unknown")

    def test_search_uses_current_claims_before_ranking_and_reinforcement(self):
        other = self.claim("door", "voice", 0.2)
        first = self.claim("desk", "camera", 1)
        self.now += 1
        second = self.claim("shelf", "camera", 1, valid_for_s=1)
        self.assertFalse(self.db.get(first).current)
        self.assertTrue(self.db.get(second).current)
        self.assertFalse(self.db.search("desk"))
        self.now += 1
        self.assertEqual(self.recall().status, "unknown")
        self.assertEqual([m.id for m in self.db.search(modality="claim", limit=1)], [other])
        self.assertFalse(self.db.get(second).current)
        self.assertEqual(self.db.get(second).hits, 0)
        history = self.db.search(history=True, reinforce=False)
        self.assertEqual(
            {m.id: m.current for m in history}, {first: False, second: False, other: True}
        )

    def test_search_checks_missing_future_and_superseded_evidence(self):
        root = self.db.remember("image", fact="scene")
        leaf = self.claim("shelf", "camera", 1, evidence=[root])
        self.now -= 1
        self.assertFalse(self.db.get(leaf).current)
        self.assertFalse(self.db.search("shelf"))
        self.now += 1
        self.assertTrue(self.db.get(leaf).current)
        self.db.remember("update", fact="scene")
        self.assertFalse(self.db.search("shelf"))
        self.assertFalse(self.db.get(leaf).current)
        self.db.forget(root)
        self.assertFalse(self.db.search("shelf"))
        self.assertFalse(self.db.search("shelf", history=True)[0].current)

    def test_claim_validity_propagates_to_descendants(self):
        parent = self.claim("desk", "camera", 1, valid_for_s=1)
        child = self.db.claim(
            "task", "next", "fetch", source="plan", confidence=1, evidence=[parent]
        )
        self.assertTrue(self.db.get(child).current)
        self.now += 1
        self.assertEqual(self.db.recall("task", "next").status, "unknown")
        self.assertEqual(self.db.search(modality="claim"), [])
        self.assertFalse(self.db.get(child).current)
        self.assertFalse(any(m.current for m in self.db.search(history=True)))

    def test_source_watermarks_expiry_and_retries(self):
        self.claim("table", "cam", 1, observed_at=99)
        key = self.claim("shelf", "cam", 0.9, valid_for_s=2, event_id="id")
        self.assertEqual(self.claim("shelf", "cam", 0.9, valid_for_s=2, event_id="id"), key)
        with self.assertRaises(EventConflictError):
            self.claim("shelf", "cam", 0.9, valid_for_s=3, event_id="id")
        self.assertEqual(self.recall().value, "shelf")
        self.now += 2
        self.assertEqual(self.recall().status, "unknown")
        self.db.forget(key)
        with self.assertRaises(EventGoneError):
            self.claim("shelf", "cam", 0.9, valid_for_s=2, event_id="id")
        self.claim("floor", "cam", 1, observed_at=100)
        self.assertIsNone(self.recall().value)
        self.claim("door", "cam", 0.9, observed_at=101)
        self.assertEqual(self.recall().value, "door")
        self.assertTrue(self.db.check_integrity())

    def test_independent_support_and_correlated_models(self):
        a = self.db.remember("photo", source="cam", payload=b"jpg", confidence=0.8)
        b = self.db.remember("frame", source="cam")
        self.claim("desk", "model-1", 0.7, evidence=[a, a])
        self.claim("desk", "model-2", 0.6, evidence=[b])
        self.assertEqual(self.recall().evidence_count, 1)
        self.claim("desk", "audio", 0.6)
        self.claim("desk", "audio", 0.6)
        result = self.recall(include_evidence=True)
        self.assertAlmostEqual(result.confidence, 0.88)
        self.assertEqual(result.evidence_count, 2)
        self.assertEqual(result.excluded, 1)
        self.assertEqual(len(result.candidates[0].evidence), 3)
        self.assertEqual(self.db.get(a).hits, 0)
        self.assertEqual(self.db.get(a).source, "cam")

    def test_dependency_loss_and_confidence_ceiling(self):
        root = self.db.remember("raw", source="mic", confidence=0.8)
        msg = self.db.claim(
            "message", "intent", "store", source="asr", confidence=0.99, evidence=[root]
        )
        key = self.claim("drawer", "planner", 1, evidence=[msg, root])
        self.assertEqual([e.id for e in self.db.trace(key)], [root, msg, key])
        self.assertAlmostEqual(self.recall().confidence, 0.8)
        self.db.set_source_trust("mic", 0.25)
        self.assertAlmostEqual(self.recall().confidence, 0.2)
        self.db.forget(root)
        self.assertEqual(self.recall().excluded, 1)
        self.assertEqual(self.recall().status, "unknown")
        with self.assertRaises(KeyError):
            self.db.trace(key)
        with self.assertRaises(KeyError):
            self.claim("new", "cam", 1, evidence=[msg], event_id="txn")
        self.assertTrue(self.claim("other", "cam", 0.8, event_id="txn"))
        self.assertTrue(self.db.check_integrity())

    def test_decay_does_not_reinforce_claims(self):
        key = self.claim("shelf", "cam", 1)
        self.now += 10
        self.assertAlmostEqual(self.recall(half_life_s=10).confidence, 0.5)
        self.assertEqual(self.recall(half_life_s=10).status, "unknown")
        self.assertEqual(self.db.get(key).hits, 0)
        self.db.search("shelf")
        self.assertEqual(self.recall(half_life_s=10).status, "unknown")

    def test_invalid_input(self):
        for opts in (
            {"evidence": [0]},
            {"evidence": [1]},
            {"evidence": [True]},
            {"valid_for_s": 0},
            {"observed_at": 101},
            {"valid_for_s": float("nan")},
        ):
            with self.assertRaises(ValueError):
                self.claim("desk", "cam", 1, **opts)
        for opts in ({"half_life_s": 0}, {"conflict_margin": -1}, {"min_confidence": 2}):
            with self.assertRaises(ValueError):
                self.recall(**opts)
        with self.assertRaises(ValueError):
            self.db.set_source_trust("cam", 1.01)
        self.assertEqual(self.db.stats()["records"], 0)

    def test_dependency_expiry_and_collection(self):
        with MemoryDB(":memory:", policy=Policy(half_life_s=1), clock=lambda: self.now) as db:
            root = db.remember("image")
            key = db.claim(
                "keys",
                "location",
                "desk",
                source="cam",
                confidence=1,
                pinned=True,
                evidence=[root],
            )
            self.now += 10
            self.assertEqual(db.recall("keys", "location").excluded, 1)
            db.maintain()
            self.assertIsNotNone(db.get(key))
            self.assertEqual(db.recall("keys", "location").status, "unknown")
            self.assertTrue(db.check_integrity())

    def test_superseded_parent_is_historical_only(self):
        key = self.claim("desk", "cam", 0.9)
        derived = self.db.claim(
            "task", "destination", "desk", source="planner", confidence=0.9, evidence=[key]
        )
        self.assertEqual(self.db.recall("task", "destination").value, "desk")
        self.now += 1
        self.claim("floor", "cam", 0.95)
        self.assertFalse(self.db.trace(derived)[0].current)
        self.assertEqual(self.db.recall("task", "destination").status, "unknown")
        self.assertEqual(self.recall().value, "floor")

    def test_fact_search_is_unchanged_and_source_trust_persists(self):
        self.db.remember("old", fact="door", source="front", observed_at=90)
        self.db.remember("new", fact="door", source="side", confidence=0.01)
        self.assertEqual(self.db.search(fact="door")[0].text, "new")
        self.claim("desk", "cam", 0.8)
        self.db.set_source_trust("cam", 0)
        self.assertEqual(self.recall().status, "unknown")
        self.db.set_source_trust("cam", 1)
        self.assertEqual(self.recall().value, "desk")

    def test_restore_trust_and_integrity(self):
        self.db.set_source_trust("cam", 0.8)
        key = self.claim("desk", "cam", 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = self.db.backup(Path(tmp) / "original.db")
            restored = MemoryDB.restore(path, Path(tmp) / "copy.db")
            with MemoryDB(restored, clock=lambda: self.now) as db:
                self.assertAlmostEqual(db.recall("keys", "location").confidence, 0.8)
                self.assertEqual(db.trace(key)[0].value, "desk")
                with closing(sqlite3.connect(restored)) as sql:
                    sql.execute("UPDATE claim_heads SET source='other'")
                    sql.commit()
                with self.assertRaises(IntegrityError):
                    db.check_integrity()
