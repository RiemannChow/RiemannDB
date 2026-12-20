import tempfile
import unittest
from pathlib import Path

from riemanndb import IntegrityError, MemoryDB


class EpisodeTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "robot"
        self.db = MemoryDB(self.path, clock=lambda: self.now)
        self.addCleanup(self.db.close)

    def observe(self, source="mic", value="table", at=90, episode="arrival", modality="audio"):
        return self.db.remember(
            value,
            source=source,
            observed_at=at,
            episode=episode,
            modality=modality,
            metadata={"subject": "keys", "property": "place", "value": value},
            payload=b"frame" * 100,
        )

    def summarize(self, **kw):
        return self.db.consolidate("arrival", "keys", "place", **kw)

    def test_replay_uses_event_time_and_no_reinforcement(self):
        key = self.observe("cam", at=91, modality="image")
        early = self.observe()
        late = self.observe("voice", at=91)
        self.observe("neighbor", episode="other", at=91)
        self.observe("far", at=97)
        first = self.db.replay_episode("arrival", limit=2)
        self.assertEqual([m.id for m in first], [early, key])
        self.assertEqual(self.db.replay_episode("arrival", after=(91, key))[0].id, late)
        self.assertEqual([m.id for m in self.db.associated(key)], [late, early])
        self.assertEqual(self.db.get(key).hits, 0)
        with self.assertRaises(ValueError):
            self.db.associated(key, window_s=-1)

    def test_corroboration_conflict_retraction_and_expiry(self):
        self.observe(at=89)
        latest = self.observe()
        self.assertIsNone(self.summarize())
        camera = self.observe("cam", modality="image")
        key = self.summarize()
        self.assertEqual(self.summarize(), key)
        self.assertEqual([e.id for e in self.db.trace(key)], [latest, camera, key])
        self.assertEqual(self.db.recall("keys", "place").value, "table")
        self.db.publish([latest, camera, key])
        self.observe("cam", "door", at=98, modality="image")
        self.assertIsNone(self.summarize())
        self.assertFalse(self.db.get(key).current)
        self.assertEqual(self.db.recall("keys", "place").status, "unknown")
        self.assertEqual(self.db.storage_report()["withdrawal_markers"], 1)
        self.observe("mic", "door", at=99)
        next_key = self.summarize(valid_for_s=3)
        self.assertEqual(self.db.recall("keys", "place").value, "door")
        self.now = 102
        self.assertFalse(self.db.get(next_key).current)
        self.assertIsNone(self.summarize(valid_for_s=3))
        self.assertTrue(self.db.check_integrity())

    def test_lifecycle_survives_restart_and_cascades(self):
        source = self.observe()
        self.observe("cam", modality="image")
        key = self.summarize()
        derived = self.db.claim(
            "task", "target", "keys", source="planner", evidence=[key], confidence=1
        )
        other = self.observe(episode="other")
        self.assertEqual(self.db.manage_episode("arrival", "pin"), 3)
        self.assertTrue(self.db.get(key).pinned)
        self.assertEqual(self.db.manage_episode("arrival", "release"), 3)
        self.assertEqual(self.db.manage_episode("arrival", "archive"), 3)
        self.assertEqual(self.db.manage_episode("arrival", "archive"), 0)
        with MemoryDB(self.path, clock=lambda: self.now) as copy:
            self.assertEqual(copy.read_payload(source), b"frame" * 100)
            self.assertEqual(copy.recall("keys", "place").value, "table")
            self.assertEqual(copy.manage_episode("arrival", "purge"), 4)
            self.assertIsNone(copy.get(derived))
            self.assertIsNotNone(copy.get(other))
            self.assertTrue(copy.check_integrity())

    def test_removed_summary_is_not_recreated_by_a_stale_retry(self):
        self.observe()
        self.observe("camera", modality="image")
        summary = self.summarize()
        self.db.purge(summary)
        self.assertIsNone(self.summarize())
        self.assertIsNone(self.summarize())
        self.assertEqual(self.db.stats()["records"], 2)
        self.observe("camera", at=95, modality="image")
        self.assertIsNotNone(self.summarize())
        self.assertTrue(self.db.check_integrity())

    def test_damaged_label_cannot_be_consolidated(self):
        self.observe()
        self.observe("camera")
        self.db._db.execute("UPDATE memories SET metadata='{}'")
        with self.assertRaises(IntegrityError):
            self.summarize()
        self.assertEqual(self.db.stats()["records"], 2)
