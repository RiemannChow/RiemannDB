import json
import secrets
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from riemanndb import CapacityError, IntegrityError, MemoryDB, Policy, ResourceLimits


class GovernanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "robot.db"

    def test_shared_limit_refreshes_existing_writers_and_rolls_back_batches(self):
        with MemoryDB(self.path) as a, MemoryDB(self.path) as b:
            first = a.remember("frame", event_id="1")
            a.publish([first])
            a.forget(first)
            a.set_storage_budget(512 * 1024, reserve_bytes=128 * 1024)
            with self.assertRaisesRegex(CapacityError, "reserved"):
                b.remember_many(
                    [
                        {"text": "first"},
                        {"text": "second", "payload": secrets.token_bytes(230 * 1024)},
                    ]
                )
            self.assertEqual(b.stats()["records"], 0)
            report = b.storage_report()
            self.assertEqual(report["retired_events"], 1)
            self.assertEqual(report["withdrawal_markers"], 1)
            self.assertEqual(report["maintenance_reserve_bytes"], 128 * 1024)
            if groups := report["occupied_by_category"]:
                self.assertTrue(
                    all(groups[label] > 0 for label in ("retry", "sync", "indexes"))
                )
                self.assertEqual(
                    sum(groups.values()), report["page_bytes"] - report["freelist_bytes"]
                )
            with self.assertRaises(CapacityError):
                a.set_storage_budget(4096)
            self.assertEqual(a.metrics()["gauges"]["page_limit_bytes"], 512 * 1024)
        with (
            MemoryDB(self.path) as a,
            MemoryDB(self.path, limits=ResourceLimits(database_bytes=384 * 1024)) as b,
        ):
            self.assertEqual(a.resource_usage()["database_limit_bytes"], 512 * 1024)
            self.assertEqual(b.resource_usage()["database_limit_bytes"], 384 * 1024)
            with self.assertRaises(CapacityError):
                a.remember("full", payload=bytes(600 * 1024))
            a.set_storage_budget(None)
            a.remember("accepted", payload=bytes(600 * 1024))
            self.assertTrue(a.check_integrity())

    @unittest.skipUnless(find_spec("sqlcipher3"), "requires SQLCipher")
    def test_encrypted_budget_survives_snapshot(self):
        key = secrets.token_bytes(32)
        with MemoryDB(self.path, key=key) as db:
            db.set_storage_budget(8 << 20, reserve_bytes=1 << 20)
            db.remember("frame", metadata={"view": "front"}, vector=[0, 1])
            copy = db.backup(self.path.with_name("backup.db"))
        with MemoryDB(copy, key=key) as db:
            self.assertEqual(db.storage_report()["page_limit_bytes"], 8 << 20)
            self.assertTrue(db.check_integrity())

    def test_damage_blocks_check_and_snapshot(self):
        cases = [
            ("UPDATE memories SET metadata=? WHERE id=1", (value,))
            for value in ("[]", "{", '{"n":1e999}', json.dumps({"id": 2}))
        ] + [
            (
                "UPDATE memories SET vector=(SELECT vector FROM memories WHERE id=2) WHERE id=1",
                (),
            ),
            ("UPDATE memories SET z=NULL WHERE id=1", ()),
            ("UPDATE memories SET fingerprint=x'00' WHERE id=1", ()),
            ("UPDATE claims SET value='other'", ()),
            ("UPDATE spaces SET dimensions=0", ()),
            ("DROP TRIGGER retire_event", ()),
        ]
        for sql, params in cases:
            with self.subTest(sql=sql, params=params), MemoryDB(":memory:") as db:
                db.remember(
                    "a", event_id="a", vector=[1, 0], metadata={"id": 1}, position=(1, 2, 3)
                )
                db.remember("b", vector=[0, 1])
                db.claim("cup", "location", "desk", source="sensor", confidence=1, evidence=[1])
                db._db.execute(sql, params)
                with self.assertRaises(IntegrityError):
                    db.check_integrity()
                with self.assertRaises(IntegrityError):
                    db.backup(self.path)
                self.assertFalse(self.path.exists())

    def test_cooling_cannot_cover_preexisting_damage(self):
        with MemoryDB(self.path, policy=Policy(cold_after_s=1), clock=lambda: now) as db:
            now = 0
            db.remember("sample", vector=[1, 2], metadata={"n": 1})
            db._db.execute("UPDATE memories SET metadata='{}'")
            now = 2
            with self.assertRaises(IntegrityError):
                db.maintain()
