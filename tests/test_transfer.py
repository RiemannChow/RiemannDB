import secrets
import struct
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from riemanndb import CapacityError, FrameStore, IntegrityError, MemoryDB, SyncResult


class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "receiver.db"
        self.source = MemoryDB(":memory:")
        self.addCleanup(self.source.close)
        self.secret = secrets.token_bytes(32)
        self.options = {"peer": self.source.replica_id, "secret": self.secret}
        self.payload = b"frame" * 1600
        self.source.publish([self.source.remember("private caption", payload=self.payload)])

    def frames(self, after=0, **opts):
        return self.source.export_chunks(
            after=after, secret=self.secret, chunk_bytes=1024, **opts
        )

    def test_export_checks_metadata_and_vectors_before_delivery(self):
        key = self.source.remember("zone", metadata={"room": 1}, vector=[1, 0])
        self.source.publish([key])
        sql = self.source._db
        original = sql.execute(
            "SELECT metadata,vector FROM memories WHERE id=?", (key,)
        ).fetchone()
        with MemoryDB(self.path) as dest:
            dest.apply_chunks(self.frames(), **self.options)
            for field, value in (
                ("metadata", '{"room":2}'),
                ("vector", struct.pack("<2f", 0, 1)),
                ("metadata", '{"room":1e999}'),
                ("vector", b"short"),
            ):
                with self.subTest(field=field, value=value):
                    sql.execute(f"UPDATE memories SET {field}=? WHERE id=?", (value, key))
                    with self.assertRaises(IntegrityError):
                        self.source.export_changes(after=1, secret=self.secret)
                    with self.assertRaises(IntegrityError):
                        list(self.frames(after=1))
                    self.assertEqual(dest.sync_cursor(self.source.replica_id), 1)
                    sql.execute(
                        "UPDATE memories SET metadata=?,vector=? WHERE id=?", (*original, key)
                    )
            dest.apply_chunks(self.frames(after=1), **self.options)
            self.assertEqual(dest.get(2).metadata, {"room": 1})
            self.assertTrue(dest.check_integrity())

    def test_durable_frame_resume_and_reconciliation(self):
        source = self.source
        path = self.path.with_suffix(".part")
        with (
            FrameStore(self.path.with_suffix(".wire"), secret=self.secret) as outgoing,
            MemoryDB(self.path) as receiver,
        ):
            self.assertEqual(receiver.sync_plan(source.feed_state())["action"], "pull")
            outgoing.append(source.stream_chunks(after=0, secret=self.secret, chunk_bytes=1024))
            frames = outgoing.frames()
            with FrameStore(path, secret=self.secret) as part:
                part.append([next(frames), next(frames)])
                self.assertGreater(part.offset, 0)
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    receiver.apply_chunks(part.frames(), **self.options)
                self.assertEqual(receiver.sync_cursor(source.replica_id), 0)
            with FrameStore(path, secret=self.secret) as part:
                with self.assertRaises(ValueError):
                    part.append(self.frames())
                part.append(outgoing.frames(part.offset))
                receiver.apply_chunks(part.frames(), **self.options)
            self.assertEqual(receiver.read_payload(1), self.payload)
            self.assertEqual(receiver.sync_plan(source.feed_state())["action"], "current")
            backup = source.backup(self.path.with_suffix(".backup"))
            restored = MemoryDB.restore(backup, self.path.with_suffix(".restored"))
            with MemoryDB(restored) as writer:
                state = writer.feed_state()
                self.assertEqual(state["generation"], 1)
                self.assertEqual(state["parent"], source.replica_id)
                self.assertEqual(receiver.sync_plan(state)["action"], "reconcile")
                receiver.retire_peer(source.replica_id)
                self.assertEqual(receiver.sync_plan(state)["action"], "pull")
                self.assertTrue(receiver.check_integrity())

    def test_compressed_stream_is_verified_and_reassembled(self):
        import zlib

        self.source._db.execute(
            "UPDATE media SET compressed=1,payload=?", (zlib.compress(self.payload),)
        )
        with MemoryDB(self.path) as db:
            db.apply_chunks(
                self.source.stream_chunks(after=0, secret=self.secret, chunk_bytes=1024),
                **self.options,
            )
            self.assertEqual(db.read_payload(1), self.payload)
        self.source._db.execute("UPDATE media SET payload=x'00'")
        with self.assertRaises(IntegrityError):
            list(self.source.stream_chunks(after=0, secret=self.secret))

    def test_drop_mix_reorder_duplicate_and_resume(self):
        parts = list(self.frames())
        other = list(self.frames())
        damaged = parts[1][:-1] + bytes([parts[1][-1] ^ 1])
        with MemoryDB(self.path) as db:
            for case in (
                [],
                parts[:-1],
                parts[1:],
                parts[::-1],
                parts + parts[-1:],
                [parts[0], damaged, *parts[2:]],
                [parts[0], *other[1:]],
            ):
                with self.assertRaises(ValueError):
                    db.apply_chunks(case, **self.options)
                self.assertEqual(db.sync_cursor(self.source.replica_id), 0)
                self.assertEqual(db.stats()["records"], 0)
            with self.assertRaises(CapacityError):
                db.apply_chunks(parts, max_bytes=2000, **self.options)
            with self.assertRaises(CapacityError):
                self.frames(max_bytes=2000)
            with self.assertRaises(ValueError):
                db.apply_chunks(parts, peer="0" * 32, secret=self.secret)
        with MemoryDB(self.path) as db:
            self.assertEqual(db.apply_chunks(self.frames(), **self.options), SyncResult(1, 1))
            self.assertEqual(db.apply_chunks(parts, **self.options), SyncResult(1))
            self.assertEqual(self.payload, db.read_payload(1))
            self.assertIsNone(self.frames(1))
            self.source.forget(1)
            self.assertEqual(
                db.apply_chunks(self.frames(1), **self.options), SyncResult(2, removed=1)
            )
            self.assertIsNone(db.get(1))

    @unittest.skipUnless(find_spec("cryptography"), "requires transport extra")
    def test_encrypted_roundtrip_never_falls_back_to_plaintext(self):
        key = secrets.token_bytes(32)
        frames = list(self.frames(encryption_key=key))
        for fragment in (b"private caption", b"frameframe"):
            self.assertNotIn(fragment, b"".join(frames))
        with self.assertRaises(ValueError):
            self.frames(encryption_key=self.secret)
        with MemoryDB(self.path) as db:
            for data, wrong in (
                (frames, None),
                (frames, secrets.token_bytes(32)),
                (self.frames(), key),
            ):
                with self.assertRaises(ValueError):
                    db.apply_chunks(data, encryption_key=wrong, **self.options)
            self.assertEqual(db.sync_cursor(self.source.replica_id), 0)
            db.apply_chunks(frames, encryption_key=key, **self.options)
            self.assertEqual(self.payload, db.read_payload(1))
            self.assertTrue(db.check_integrity())

    def test_attachment_above_original_packet_limit(self):
        payload = b"x" * (32 * 1024**2 + 1)
        self.source.publish([self.source.remember("large", payload=payload)])
        with MemoryDB(":memory:") as db:
            db.apply_chunks(self.frames(), **self.options)
            parts = self.source.export_chunks(after=1, secret=self.secret)
            self.assertEqual(db.apply_chunks(parts, **self.options), SyncResult(2, 1))
            self.assertEqual(db.read_payload(2), payload)
