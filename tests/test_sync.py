import secrets
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from riemanndb import CapacityError, MemoryDB, Policy, SyncResult


class SyncTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.now = 100
        self.secret = secrets.token_bytes(32)
        self.a, self.b = self.open("sensor"), self.open("base")
        self.sender = self.a.replica_id

    def open(self, name, **kw):
        db = MemoryDB(self.root / name, clock=lambda: self.now, **kw)
        self.addCleanup(db.close)
        return db

    def packet(self, after=0, **opts):
        return self.a.export_changes(after=after, secret=self.secret, **opts)

    def apply(self, data):
        return self.b.apply_changes(data, peer=self.sender, secret=self.secret)

    def test_withdrawal_after_expiry_and_broken_evidence_chain(self):
        raw = self.a.remember("frame", modality="image")
        self.a.publish([raw])
        self.b = self.open("short", policy=Policy(half_life_s=1))
        self.apply(self.packet())

        def derive(parent, value):
            return self.b.claim(
                "parcel",
                value,
                value,
                source="reader",
                confidence=1,
                pinned=True,
                evidence=[parent],
            )

        direct = derive(1, "address")
        first = derive(1, "first")
        second = derive(1, "second")
        left = derive(first, "left")
        right = derive(second, "right")
        self.b.forget(first)
        self.now += 15
        self.assertEqual(self.b.maintain()["expired"], 1)
        self.b.forget(second)
        self.b.close()
        self.b = self.open("short")
        other = self.open("other")
        other.publish([other.remember("unrelated")])
        self.b.apply_changes(
            other.export_changes(after=0, secret=self.secret),
            peer=other.replica_id,
            secret=self.secret,
        )
        self.a.purge(raw)
        packet = self.packet(1)
        self.assertEqual(self.apply(packet), SyncResult(2, removed=3))
        self.assertEqual(self.apply(packet), SyncResult(2))
        for key in (direct, left, right):
            self.assertIsNone(self.b.get(key))
        self.assertEqual(self.b.recall("parcel", "address").status, "unknown")
        self.assertFalse(self.b.search("address", history=True, reinforce=False))
        self.assertEqual([m.text for m in self.b.search(history=True)], ["unrelated"])
        self.assertTrue(self.b.check_integrity())

    def test_withdrawal_after_receiver_eviction_rolls_back_with_cursor(self):
        self.a.publish([self.a.remember("frame", importance=0)])
        self.b = self.open("limited", policy=Policy(budget_bytes=810))
        self.apply(self.packet())
        child = self.b.claim(
            "parcel",
            "address",
            "address",
            source="reader",
            confidence=1,
            pinned=True,
            evidence=[1],
        )
        self.b.remember("keep" * 90, pinned=True, vector=[1])
        self.assertIsNone(self.b.get(1))
        self.a.purge(1)
        self.a.publish([self.a.remember("bad dimensions", vector=[1, 2])])
        with self.assertRaisesRegex(ValueError, "dimensions"):
            self.apply(self.packet(1))
        self.assertEqual(self.b.sync_cursor(self.sender), 1)
        self.assertIsNotNone(self.b.get(child))
        self.assertEqual(self.apply(self.packet(1, limit=1)), SyncResult(2, removed=1))
        self.assertIsNone(self.b.get(child))
        self.assertTrue(self.b.check_integrity())

    def test_missing_evidence_invalidates_only_its_own_source(self):
        old = self.a.claim("cup", "place", "desk", source="cam", confidence=1)
        reference = self.a.claim("cup", "place", "tray", source="other", confidence=1)
        self.a.publish([old, reference])
        self.apply(self.packet())
        self.now += 1
        frame = self.a.remember("photo")
        replacement = self.a.claim(
            "cup", "place", "shelf", source="cam", confidence=1, evidence=[frame]
        )
        self.a.publish([frame, replacement])
        self.a.forget(frame)
        self.apply(self.packet(2))
        self.assertEqual(self.b.recall("cup", "place").value, "tray")
        self.assertTrue(self.b.check_integrity())

    def test_replacement_before_withdrawal_is_packet_independent(self):
        split = self.open("split")
        old = self.a.remember("desk", fact="cup.place", observed_at=10, confidence=0.6)
        self.a.publish([old])
        first = self.packet()
        self.apply(first)
        split.apply_changes(first, peer=self.sender, secret=self.secret)
        new = self.a.remember("shelf", fact="cup.place", observed_at=10, confidence=0.9)
        self.a.publish([new])
        self.a.forget(old)
        result = self.apply(self.packet(1))
        for cursor in (1, 2):
            partial = split.apply_changes(
                self.packet(cursor, limit=1), peer=self.sender, secret=self.secret
            )
        self.assertEqual(partial.cursor, result.cursor)
        for db in (self.a, self.b, split):
            self.assertEqual([m.text for m in db.search(fact="cup.place")], ["shelf"])
            self.assertTrue(db.check_integrity())

    def test_expired_replacement_before_export_and_in_transit(self):
        def share(value, ttl=None):
            key = self.a.claim(
                "cup", "place", value, source="cam", confidence=1, valid_for_s=ttl
            )
            self.a.publish([key])

        share("desk")
        transit = self.open("transit")
        first = self.packet()
        self.apply(first)
        transit.apply_changes(first, peer=self.sender, secret=self.secret)
        self.now += 1
        share("shelf", 1)
        delayed = self.packet(1)
        self.now += 2
        expired = self.packet(1)
        self.assertNotIn(b"shelf", expired)
        self.assertNotIn(b"cup", expired)
        self.assertEqual(self.apply(expired), SyncResult(2, skipped=1))
        self.assertEqual(
            transit.apply_changes(delayed, peer=self.sender, secret=self.secret),
            SyncResult(2, skipped=1),
        )
        self.b.close()
        self.b = self.open("base")
        self.assertEqual(self.apply(first), SyncResult(2))
        for db in (self.a, self.b, transit):
            self.assertEqual(db.recall("cup", "place").status, "unknown")
            self.assertTrue(db.check_integrity())
        share("tray")
        self.apply(self.packet(2))
        self.assertEqual(self.b.recall("cup", "place").value, "tray")

    def test_opt_in_replay_restart_and_backup(self):
        private = self.a.remember("private")
        k = self.a.remember(
            "photo",
            modality="image",
            payload=b"jpeg",
            source="cam",
            vector=[1, 2],
            space="v",
            position=(1, 2, 3),
            metadata={"光": 1},
            pinned=True,
        )
        c = self.a.claim("cup", "place", "desk", confidence=1, source="model", evidence=[k])
        with self.assertRaisesRegex(ValueError, "evidence"):
            self.a.publish([private, c])
        self.assertIsNone(self.packet())
        self.assertEqual(self.a.publish([k, k, c]), 2)
        self.assertEqual(self.a.publish([k]), 0)
        self.b.remember("local")
        first = self.packet(limit=1)
        self.assertNotIn(b"private", first)
        self.assertEqual(self.apply(first), SyncResult(1, 1))
        self.assertEqual(self.apply(first), SyncResult(1))
        self.b.close()
        self.b = self.open("base")
        self.assertEqual(
            self.apply(self.packet(self.b.sync_cursor(self.sender))), SyncResult(2, 1)
        )
        photo = self.b.search(vector=[1, 2], space="v", near=(1, 2, 3), radius=0)[0]
        self.assertEqual(photo.metadata, {"光": 1})
        self.assertFalse(photo.pinned)
        self.assertEqual(photo.source, self.sender + "/cam")
        self.assertEqual(self.b.read_payload(photo.id), b"jpeg")
        with self.assertRaises(ValueError):
            self.b.publish([photo.id])
        self.assertEqual(self.b.recall("cup", "place").value, "desk")
        self.assertIsNone(self.packet(after=2))
        self.b.backup(self.root / "backup")
        copy = self.open("backup", read_only=True)
        self.assertEqual(copy.replica_id, self.b.replica_id)
        self.assertEqual(copy.sync_cursor(self.sender), 2)
        with self.assertRaises(PermissionError):
            copy.apply_changes(first, peer=self.sender, secret=self.secret)
        self.assertTrue(self.b.check_integrity())

    def test_wrong_peer_gap_tampering_and_limits(self):
        self.a.publish(self.a.remember_many([{"text": "one"}, {"text": "two"}]))
        first = self.packet(limit=1)
        for p in [first[:-1], first[:-1] + b"!", b"", self.packet(1)]:
            with self.assertRaises(ValueError):
                self.apply(p)
        for peer, secret in [
            (self.sender, b"x" * 32),
            ("0" * 32, self.secret),
            (self.b.replica_id, self.secret),
        ]:
            with self.assertRaises(ValueError):
                self.b.apply_changes(first, peer=peer, secret=secret)
        self.assertEqual(self.b.sync_cursor(self.sender), 0)
        self.assertEqual(self.b.stats()["records"], 0)
        for opts in [{"limit": True}, {"limit": 513}, {"after": -1}]:
            with self.assertRaises(ValueError):
                self.packet(**opts)
        with self.assertRaises(CapacityError):
            self.packet(max_bytes=len(first) - 1)
        self.assertEqual(self.packet(max_bytes=len(first)), first)

    def test_transaction_rolls_back_on_dimension_or_budget_error(self):
        self.a.publish([self.a.remember("ok"), self.a.remember("large", vector=[1, 0])])
        self.b.remember("different", vector=[1])
        with self.assertRaisesRegex(ValueError, "dimensions"):
            self.apply(self.packet())
        self.assertEqual(self.b.sync_cursor(self.sender), 0)
        self.assertFalse(self.b.search("ok"))
        self.b = self.open("tiny", policy=Policy(budget_bytes=250))
        with self.assertRaises(CapacityError):
            self.apply(self.packet())
        self.assertEqual(self.b.stats()["records"], 0)
        self.assertEqual(self.b.sync_cursor(self.sender), 0)

    def test_snapshot_restore_reseeds_a_writer_without_reusing_acks(self):
        self.a.publish([self.a.remember("before", fact="cup")])
        snapshot = self.a.backup(self.root / "snapshot")
        self.a.publish([self.a.remember("after snapshot")])
        old_packet = self.packet()
        self.assertEqual(self.apply(old_packet).cursor, 2)
        self.b.claim("item", "label", "derived", evidence=[2], confidence=1, source="cam")
        self.b.remember("local")
        MemoryDB.upgrade(snapshot, self.root / "upgraded")
        self.assertEqual(self.open("upgraded").replica_id, self.sender)
        for name in ("restored", "another"):
            MemoryDB.restore(snapshot, self.root / name)
        restored = self.open("restored")
        peer = restored.replica_id
        self.assertEqual(len({peer, self.sender, self.open("another").replica_id}), 3)
        self.assertEqual(self.open("snapshot", read_only=True).replica_id, self.sender)
        restored.publish([restored.remember("replacement")])
        self.assertEqual(self.b.sync_cursor(peer), 0)
        with self.assertRaises(ValueError):
            self.b.retire_peer(peer)
        with self.assertRaises(PermissionError):
            self.open("snapshot", read_only=True).retire_peer(self.sender)
        self.assertEqual(self.b.retire_peer(self.sender), 3)
        self.assertEqual(self.b.retire_peer(self.sender), 0)
        self.b.close()
        self.b = self.open("base")
        with self.assertRaisesRegex(ValueError, "retired"):
            self.apply(old_packet)
        self.a.publish([self.a.remember("old feed")])
        with self.assertRaisesRegex(ValueError, "retired"):
            self.b.apply_chunks(
                self.a.export_chunks(after=2, secret=self.secret),
                peer=self.sender,
                secret=self.secret,
            )
        for _ in range(2):
            frames = restored.export_chunks(after=self.b.sync_cursor(peer), secret=self.secret)
            self.b.apply_chunks(frames, peer=peer, secret=self.secret)
        self.assertEqual(self.b.sync_cursor(peer), 2)
        self.assertCountEqual(
            [m.text for m in self.b.search()], ["local", "before", "replacement"]
        )
        self.assertTrue(self.b.check_integrity())

    def test_independent_fact_withdrawal_before_or_after_catchup(self):
        old = self.open("old")
        old.publish([old.remember("desk", fact="cup.place", observed_at=10)])
        latest = self.a.remember("shelf", fact="cup.place", observed_at=20)
        self.a.publish([latest])
        first = self.packet()
        self.a.purge(latest)
        for text in (b"shelf", b"cup.place"):
            self.assertNotIn(text, self.packet())
        for mode in ("batch", "chunk"):
            for timing in ("online", "offline", "new"):
                name = mode + timing
                dest = self.open(name)

                def receive(source, dest, mode=mode):
                    peer = source.replica_id
                    export = source.export_changes if mode == "batch" else source.export_chunks
                    apply = dest.apply_changes if mode == "batch" else dest.apply_chunks
                    data = export(after=dest.sync_cursor(peer), secret=self.secret)
                    if mode == "chunk":
                        data = list(data)
                    result = apply(data, peer=peer, secret=self.secret)
                    self.assertEqual(
                        apply(data, peer=peer, secret=self.secret), SyncResult(result.cursor)
                    )

                if timing != "new":
                    receive(old, dest)
                if timing == "online":
                    dest.apply_changes(first, peer=self.sender, secret=self.secret)
                receive(self.a, dest)
                dest.close()
                dest = self.open(name)
                if timing == "new":
                    receive(old, dest)
                self.assertEqual(dest.sync_cursor(self.sender), 2)
                self.assertFalse(dest.search(fact="cup.place", reinforce=False))
                dest.remember("same", fact="cup.place", observed_at=20)
                self.assertFalse(dest.search(fact="cup.place", reinforce=False))
                dest.remember("newer", fact="cup.place", observed_at=21)
                self.assertEqual(dest.search(fact="cup.place")[0].text, "newer")
                self.assertTrue(dest.check_integrity())

    def test_offline_ties_converge_in_both_directions(self):
        for store, text in [(self.a, "alpha"), (self.b, "beta")]:
            store.publish([store.remember(text, fact="where", confidence=0.7)])
        self.apply(self.packet())
        self.a.apply_changes(
            self.b.export_changes(after=0, secret=self.secret),
            peer=self.b.replica_id,
            secret=self.secret,
        )
        for store in [self.a, self.b]:
            self.assertEqual(
                store.search()[0].text, "alpha" if self.sender > self.b.replica_id else "beta"
            )
            self.assertEqual(len(store.search(history=True)), 2)
            self.assertEqual(store.stats()["records"], 2)

    def test_withdrawals_and_replay_after_purge(self):
        k = self.a.remember("secret", fact="where")
        c = self.a.claim("box", "place", "desk", source="cam", confidence=1, evidence=[k])
        self.a.publish([k, c])
        old = self.packet()
        self.apply(old)
        self.b.claim("task", "go", "desk", source="robot", confidence=1, evidence=[2])
        self.assertEqual(self.a.purge(k), 2)
        self.assertNotIn(b"secret", self.packet())
        result = self.apply(self.packet(2))
        self.assertEqual(result.removed, 3)
        self.assertEqual(self.apply(old), SyncResult(result.cursor))
        self.assertFalse(self.b.search(history=True))
        self.assertTrue(self.b.check_integrity())
        self.assertTrue(self.a.check_integrity())

    def test_expiry_and_missing_parent_fail_closed(self):
        self.a = self.open("short", policy=Policy(half_life_s=1, cold_after_s=0))
        self.sender = self.a.replica_id
        k = self.a.remember("frame", vector=[1, 2])
        c = self.a.claim("cup", "place", "shelf", source="vision", confidence=1, evidence=[k])
        self.a.publish([k, c])
        self.apply(self.packet(limit=1))
        self.assertGreater(self.b.search(vector=[1, 2])[0].similarity, 0.99)
        self.b.purge(1)
        self.assertEqual(self.apply(self.packet(1)).skipped, 1)
        delayed = self.packet()
        self.now += 10
        self.b = self.open("other")
        self.assertEqual(self.apply(delayed).skipped, 2)
        self.a.maintain()
        self.assertNotIn(b"frame", self.packet())
        self.assertEqual(self.apply(self.packet(2)).cursor, 4)

    @unittest.skipUnless(find_spec("sqlcipher3"), "requires SQLCipher")
    def test_encrypted_peers_and_cascade(self):
        self.a = self.open("a.enc", key=secrets.token_bytes(32))
        self.b = self.open("b.enc", key=secrets.token_bytes(32))
        self.sender = self.a.replica_id
        self.a.publish([self.a.remember("a")])
        self.assertEqual(self.apply(self.packet()).inserted, 1)
        self.a.forget(1)
        self.assertEqual(self.apply(self.packet(1)).removed, 1)
        self.assertTrue(self.b.check_integrity())

    def test_offline_peer_misses_replacement_before_withdrawal(self):
        first = self.a.remember("desk", fact="cup.place", observed_at=1)
        claim = self.a.claim("cup", "place", "desk", observed_at=1, source="cam", confidence=1)
        other = self.a.claim(
            "cup", "place", "kitchen", observed_at=1, source="voice", confidence=0.1
        )
        self.a.publish([first, claim, other])
        self.apply(self.packet())
        self.assertEqual(self.b.recall("cup", "place").value, "desk")
        latest = self.a.remember("drawer", fact="cup.place", observed_at=2)
        revised = self.a.claim(
            "cup", "place", "drawer", observed_at=2, source="cam", confidence=1
        )
        self.a.publish([latest, revised])
        self.a.forget(latest)
        self.a.purge(revised)
        for receiver in [self.b, self.open("late")]:
            self.b = receiver
            while packet := self.packet(after=self.b.sync_cursor(self.sender), limit=1):
                self.apply(packet)
            self.assertFalse(self.b.search(fact="cup.place"))
            self.assertIsNone(self.b.recall("cup", "place").value)
            self.assertEqual(self.b.stats()["records"], 1)
            self.assertTrue(self.b.check_integrity())
        self.assertEqual(self.a.get(first).text, "desk")
        self.assertFalse(self.a.get(first).current)
        with self.assertRaises(ValueError):
            self.a.publish([first])
        self.assertTrue(self.a.check_integrity())
