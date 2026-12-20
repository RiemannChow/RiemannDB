import json
import secrets
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from riemanndb import MemoryDB, Policy
from riemanndb.admin import main


class MetricsTests(unittest.TestCase):
    def test_observation_counts_and_privacy(self):
        with MemoryDB(":memory:") as db:
            key = db.remember(
                "secret",
                source="private",
                fact="secret",
                event_id="private",
                metadata={"model": "sensitive"},
                payload=b"hidden",
            )
            db.search("secret", reinforce=False)
            with self.assertRaises(ValueError):
                db.search("secret", limit=0)
            db.publish([key])
            metrics = db.metrics()
            self.assertEqual(metrics["gauges"]["published_records"], 1)
            search = metrics["operations"]["search"]
            self.assertEqual(search["count"], 2)
            self.assertEqual(search["errors"], 1)
            counts = list(search["buckets"].values())
            self.assertEqual(counts, sorted(counts))
            self.assertEqual(counts[-1], 2)
            search["buckets"]["+Inf"] = 99
            text = db.prometheus()
            self.assertTrue(text.endswith("\n"))
            self.assertIn(
                'riemanndb_operation_seconds_bucket{operation="search",le="+Inf"} 2\n', text
            )
            self.assertIn('riemanndb_operation_errors_total{operation="search"} 1\n', text)
            for field in ["secret", "private", "sensitive", "hidden", db.replica_id]:
                self.assertNotIn(field, text + json.dumps(metrics))
            self.assertEqual(db.get(key).hits, 0)
            db.forget(key)
            self.assertEqual(db.metrics()["gauges"]["withdrawal_markers"], 1)

    def test_monotonic_buckets_and_expiry(self):
        now = 0
        with MemoryDB(":memory:", policy=Policy(half_life_s=1), clock=lambda: now) as db:
            with patch("riemanndb.metrics.time.perf_counter", side_effect=[0, 0.001, 1, 8]):
                db.remember("a")
                db.remember("b")
            now = 100
            report = db.metrics()
            self.assertEqual(report["gauges"]["expired_records"], 2)
            self.assertEqual(report["gauges"]["records"], 2)
            counts = report["operations"]["remember"]["buckets"]
            self.assertEqual(
                [counts[k] for k in ("0.0005", "0.001", "5", "+Inf")], [0, 1, 1, 2]
            )
            self.assertEqual(db.maintain()["expired"], 2)
            self.assertEqual(db.metrics()["gauges"]["expired_records"], 0)


class AdminTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.file = self.root / "private.db"
        with MemoryDB(self.file, policy=Policy(budget_bytes=1024)) as db:
            db.remember("private", payload=b"private")
            db.start_maintenance()
            self.assertEqual(db.metrics()["gauges"]["maintenance_running"], 1)

    def run_cli(self, *args, code=0):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertEqual(main([str(v) for v in args]), code, err.getvalue())
        self.assertNotIn("private", out.getvalue() + err.getvalue())
        if code == 1:
            self.assertEqual(out.getvalue(), "")
            self.assertFalse(json.loads(err.getvalue())["ok"])
            return json.loads(err.getvalue())["error"]
        self.assertEqual(err.getvalue(), "")
        return out.getvalue() if args[0] == "metrics" else json.loads(out.getvalue())

    def test_protect_drills_before_rotating_and_alerts_are_redacted(self):
        vault = self.root / "vault"
        report = self.run_cli("protect", self.file, vault, "--keep", 1)
        self.assertTrue(report["restore_verified"])
        first = next(vault.glob("*/*.db"))
        self.assertEqual(self.run_cli("drill", first, self.root)["records"], 1)
        with patch("riemanndb.operations.drill", side_effect=OSError("private")):
            self.run_cli("protect", self.file, vault, "--keep", 1, code=1)
        self.assertTrue(first.is_file())
        self.assertEqual(self.run_cli("protect", self.file, vault, "--keep", 1)["pruned"], 1)
        self.assertFalse(first.exists())
        self.assertEqual(len(list(vault.glob("*/*.verified"))), 1)
        result = self.run_cli("diagnose", self.file, "--min-free-bytes", 2**62, code=3)
        self.assertIn("disk_free", result["alerts"])

    def test_rollback_refuses_diverged_files(self):
        slot = self.root / "slot"
        self.run_cli("rollout", self.file, slot)
        current = slot / "current.db"
        self.assertEqual(current.resolve(), (slot / "next.db").resolve())
        self.run_cli("rollback", slot)
        self.assertEqual(current.resolve(), self.file.resolve())
        self.run_cli("rollback", slot, code=1)
        slot = self.root / "other"
        self.run_cli("rollout", self.file, slot)
        with MemoryDB(slot / "current.db") as db:
            db.remember("new")
        self.assertEqual(self.run_cli("rollback", slot, code=1), "RuntimeError")
        self.assertEqual((slot / "current.db").resolve(), (slot / "next.db").resolve())

    def test_read_only_inspection(self):
        before = self.file.read_bytes()
        self.assertTrue(
            self.run_cli("status", self.file, "--warn-at", "0.01", code=3)["budget_warning"]
        )
        self.assertFalse(self.run_cli("status", self.file)["budget_warning"])
        metrics = self.run_cli("metrics", self.file)
        self.assertIn("riemanndb_records 1\n", metrics)
        self.assertNotIn("maintenance_running", metrics)
        self.assertNotIn("operation_seconds", metrics)
        self.assertEqual(self.file.read_bytes(), before)
        with MemoryDB(self.file, read_only=True) as db:
            self.assertEqual(db.metrics()["operations"], {})
            self.assertEqual(db.get(1).hits, 0)

    def test_main_file_pressure_is_separate_from_logical_budget(self):
        before = self.file.read_bytes()
        args = (self.file, "--database-bytes", str(len(before)))
        status = self.run_cli("status", *args, "--warn-at", "0.75", code=3)
        self.assertTrue(status["page_warning"])
        self.assertFalse(status["budget_warning"])
        self.assertIn("riemanndb_page_headroom_bytes", self.run_cli("metrics", *args))
        self.assertEqual(self.file.read_bytes(), before)

    def test_inspection_never_initializes_files(self):
        missing = self.root / "missing"
        for cmd in ("check", "metrics", "maintain", "status"):
            self.run_cli(cmd, missing, code=1)
            self.assertFalse(missing.exists())
        with closing(sqlite3.connect(missing)) as db:
            db.execute("CREATE TABLE unrelated (x)")
        before = missing.read_bytes()
        self.run_cli("maintain", missing, code=1)
        self.assertEqual(before, missing.read_bytes())

    def test_backup_restore_repair_and_maintenance(self):
        backup = self.root / "snapshot"
        restored = self.root / "copy"
        self.run_cli("backup", self.file, backup)
        self.run_cli("restore", backup, restored)
        self.assertEqual(self.run_cli("restore", backup, restored, code=1), "FileExistsError")
        self.assertEqual(self.run_cli("backup", self.file, backup, code=1), "FileExistsError")
        with MemoryDB(restored) as db:
            db._db.execute("DELETE FROM words")
        self.assertEqual(self.run_cli("check", restored, code=1), "IntegrityError")
        for cmd in ("rebuild", "maintain", "compact", "check"):
            self.assertTrue(self.run_cli(cmd, restored)["ok"])
        with MemoryDB(restored) as db:
            self.assertEqual(db.read_payload(db.search()[0].id), b"private")

    @unittest.skipUnless(find_spec("sqlcipher3"), "requires SQLCipher")
    def test_encrypted_backup_and_restore(self):
        path = self.root / "secret.key"
        path.write_bytes(secrets.token_bytes(32))
        path.chmod(0o600)
        enc = self.root / "encrypted"
        self.run_cli("backup", self.file, enc, "--destination-key-file", path)
        self.run_cli("status", enc, code=1)
        self.assertTrue(self.run_cli("status", enc, "--key-file", path)["encrypted"])
        self.run_cli("restore", enc, self.root / "copy", "--key-file", path)
        self.run_cli("check", self.root / "copy", "--key-file", path)
