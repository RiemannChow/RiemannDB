import os
import secrets
import sqlite3
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from riemanndb import EncryptionError, EventGoneError, MemoryDB, Policy, ResourceLimits


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "profile ?#.db"
        self.key = secrets.token_bytes(32)

    def test_fail_closed(self):
        for key in (b"", b"x" * 31, "not a key", False):
            with self.assertRaises(ValueError):
                MemoryDB(self.path, key=key)
        with patch.dict(sys.modules, {"sqlcipher3": None}), self.assertRaises(EncryptionError):
            MemoryDB(self.path, key=self.key)
        self.assertFalse(self.path.exists())
        with self.assertRaises(ValueError):
            MemoryDB.open_profile(self.root, "profile", key=None)

    def test_reader_never_writes_or_migrates(self):
        with self.assertRaises(FileNotFoundError):
            MemoryDB(self.path, read_only=True)
        with MemoryDB(self.path) as db:
            i = db.remember("door")
        before = self.path.read_bytes()
        with MemoryDB(self.path, read_only=True) as db:
            self.assertTrue(db.health_check()["read_only"])
            self.assertEqual(db.search("door")[0].hits, 0)
            self.assertEqual(db.get(i).hits, 0)
            for write in (
                lambda: db.remember("new"),
                lambda: db.search(reinforce=True),
                lambda: db.forget(i),
                lambda: db.purge(i),
                db.start_maintenance,
                lambda: db.backup(self.root / "leak"),
                db.maintain,
                db.compact,
                lambda: db.set_source_trust("front", 0.3),
                db.rebuild_indexes,
            ):
                with self.assertRaises(PermissionError):
                    write()
            with self.assertRaises(sqlite3.OperationalError):
                db._db.execute("DELETE FROM memories")
        self.assertEqual(before, self.path.read_bytes())

    def test_local_purge_across_missing_intermediate_claims(self):
        for order in ("ttl", "forward", "reverse"):
            with self.subTest(order=order):
                self._purge_chain(order)

    def _purge_chain(self, order):
        now = 100
        path = self.root / order
        with MemoryDB(path, policy=Policy(half_life_s=1), clock=lambda: now) as db:
            root = db.remember("frame", pinned=True)
            other = db.remember("unrelated", pinned=True)

            def derive(label, *parents, pinned=False):
                return db.claim(
                    "parcel",
                    label,
                    label,
                    source="cam",
                    evidence=parents,
                    confidence=1,
                    pinned=pinned,
                )

            first = derive("label", root)
            second = derive("reading", first)
            leaf = derive("address", second, other, pinned=True)
            shared = derive("summary", first, root, pinned=True)
            if order == "ttl":
                now += 20
                self.assertEqual(db.maintain()["expired"], 2)
            else:
                for key in [first, second] if order == "forward" else [second, first]:
                    self.assertTrue(db.forget(key))

        with MemoryDB(path, clock=lambda: now) as db:
            for key in (leaf, shared):
                self.assertIsNotNone(db.get(key))
                with self.assertRaises(KeyError):
                    db.trace(key)
            self.assertEqual(db.purge(root), 3)
            self.assertIsNone(db.get(leaf))
            self.assertIsNone(db.get(shared))
            self.assertEqual([m.id for m in db.search(history=True)], [other])
            self.assertEqual(db.purge(root), 0)
            self.assertTrue(db.check_integrity())

    def test_purge_dependencies_and_watermarks(self):
        with MemoryDB(self.path, clock=lambda: 30) as db:
            key = db.remember(
                "privatecaption",
                payload=b"sensitive picture",
                event_id="1",
                fact="privatefact",
                observed_at=20,
                position=(0, 0, 0),
                vector=[1, 0],
            )
            derived = db.claim(
                "privatesubject",
                "location",
                "privateroom",
                source="vision",
                evidence=[key],
                confidence=0.9,
                observed_at=20,
            )
            db.claim(
                "task",
                "go",
                "privateroom",
                source="planner",
                evidence=[derived, key],
                confidence=1,
                pinned=True,
            )
            keep = db.remember("keep", position=(1, 0, 0))
            if db.backend == "rust":
                db.build_vector_index(persist=True)
            with (
                patch("riemanndb.recovery.rebuild", side_effect=RuntimeError("interrupted")),
                self.assertRaises(RuntimeError),
            ):
                db.purge(key)
            self.assertEqual(db.stats()["records"], 4)
            self.assertEqual(db.purge(key), 3)
            self.assertEqual(db.purge(key), 0)
            self.assertFalse(db.search("privatecaption"))
            self.assertEqual([m.id for m in db.search(near=(1, 0, 0), radius=0.1)], [keep])
            if db.backend == "rust":
                with self.assertRaises(LookupError):
                    db.load_vector_index()
                self.assertEqual(db.resource_usage()["index_reserved_bytes"], 0)
            self.assertTrue(db.check_integrity())
        for token in (
            b"privatecaption",
            b"privatesubject",
            b"privateroom",
            b"privatefact",
            b"sensitive picture",
        ):
            self.assertNotIn(token, self.path.read_bytes())
        with MemoryDB(self.path, clock=lambda: 30) as db:
            with self.assertRaises(EventGoneError):
                db.remember("retry", event_id="1")
            for t in (19, 20, 21):
                db.remember("a", fact="privatefact", observed_at=t)
                db.claim(
                    "privatesubject",
                    "location",
                    "door",
                    source="vision",
                    confidence=1,
                    observed_at=t,
                )
                self.assertEqual(bool(db.search(fact="privatefact")), t == 21)
                self.assertEqual(bool(db.recall("privatesubject", "location").value), t == 21)
            self.assertTrue(db.check_integrity())


@unittest.skipUnless(find_spec("sqlcipher3"), "optional SQLCipher driver")
class EncryptionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "encrypted #?.db"
        self.key = secrets.token_bytes(32)
        self.other = secrets.token_bytes(32)

    def test_rotation_restore_and_wrong_keys(self):
        backup = self.root / "snapshot.db"
        rotated = self.root / "rotated.db"
        limits = ResourceLimits(database_bytes=8 << 20, cache_bytes=1 << 20)
        with MemoryDB(self.path, key=self.key, limits=limits) as db:
            db.remember(
                "privatephrase", payload=b"privatepayload", position=(1, 2, 3), vector=[1, 2]
            )
            self.assertEqual(db.resource_usage()["cache_target_bytes"], 1 << 20)
            self.assertIsInstance(db.health_check()["page_bytes"], int)
            db.start_maintenance(interval_s=30)
            db.stop_maintenance()
            db.backup(backup)
            db.backup(rotated, key=self.other)
            with self.assertRaises(FileExistsError):
                db.backup(rotated)
        for file in (self.path, backup, rotated):
            data = file.read_bytes()
            for token in (b"SQLite format", b"privatephrase", b"privatepayload"):
                self.assertNotIn(token, data)
            if os.name == "posix":
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(sqlite3.DatabaseError):
                MemoryDB(file)
        with self.assertRaises(EncryptionError):
            MemoryDB(self.path, key=self.other)
        output = self.root / "restored"
        with self.assertRaises(EncryptionError):
            MemoryDB.restore(rotated, output, key=self.key)
        self.assertFalse(output.exists())
        MemoryDB.restore(rotated, output, key=self.other)
        with MemoryDB(output, key=self.other, read_only=True) as db:
            self.assertTrue(db.health_check()["encrypted"])
            self.assertEqual(
                db.search("privatephrase", vector=[1, 2], near=(1, 2, 3), radius=1)[0].id, 1
            )
            self.assertEqual(db.read_payload(1), b"privatepayload")
            with self.assertRaises(PermissionError):
                db.forget(1)
        with MemoryDB(backup, key=self.key) as db:
            self.assertEqual(db.purge(1), 1)
            self.assertTrue(db.check_integrity())

    def test_plain_to_encrypted_preserves_all_indexes(self):
        target = self.root / "new.db"
        with MemoryDB(self.path) as db:
            photo = db.remember("image", vector=[1, 2], payload=b"abc", position=(1, 2, 3))
            db.claim("cup", "place", "home", source="cam", evidence=[photo], confidence=1)
            if db.backend == "rust":
                db.build_vector_index(persist=True)
            db.backup(target, key=self.key)
            self.assertEqual(db.stats()["records"], 2)
        with MemoryDB(target, key=self.key) as db:
            self.assertTrue(db.check_integrity())
            self.assertEqual(db.recall("cup", "place").value, "home")
            self.assertEqual(db.search("image", near=(1, 2, 3), radius=0)[0].id, photo)
            if db.backend == "rust":
                self.assertEqual(db.load_vector_index(), 1)

    def test_profile_separation(self):
        root = self.root / "accounts"
        with MemoryDB.open_profile(root, "../person A", key=self.key) as db:
            db.remember("alpha")
        with MemoryDB.open_profile(root, "B", key=self.other) as db:
            self.assertFalse(db.search())
            db.remember("beta")
        with MemoryDB.open_profile(root, "../person A", key=self.key, read_only=True) as db:
            self.assertEqual([m.text for m in db.search()], ["alpha"])
        with self.assertRaises(EncryptionError):
            MemoryDB.open_profile(root, "B", key=self.key)
        self.assertEqual(len(list(root.iterdir())), 2)
        if os.name == "posix":
            root.chmod(0o755)
            with self.assertRaises(PermissionError):
                MemoryDB.open_profile(root, "B", key=self.other)
