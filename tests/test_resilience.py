"""Reproducible network schedules and crash images on disposable SQLite files."""

import random
import secrets
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from riemanndb import CapacityError, MemoryDB, SyncResult


class ResilienceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.secret = secrets.token_bytes(32)

    def test_three_disconnected_writers_converge(self):
        for seed in (7, 31, 91):
            with self.subTest(seed=seed), ExitStack() as stack:
                self.exercise_schedule(seed, stack)

    def exercise_schedule(self, seed, stack):
        rand = random.Random(seed)

        def connect(i):
            return stack.enter_context(
                MemoryDB(self.root / f"{seed}-{i}.db", clock=lambda: 100)
            )

        devices = [connect(i) for i in range(3)]
        routes = [(i, j) for i in range(3) for j in range(3) if i != j]
        for i, device in enumerate(devices):
            device.publish([device.remember(f"vote{i}", fact="shared", observed_at=12)])
            device.publish(
                [device.remember(f"old{i}", fact=f"slot{i}", observed_at=5, confidence=0.1)]
            )

        def deliver(i, j):
            a, b = devices[i], devices[j]
            peer = a.replica_id
            after = b.sync_cursor(peer)
            packet = a.export_changes(
                after=after, secret=self.secret, limit=rand.choice([1, 2, 5, 9])
            )
            if packet is None:
                return False
            result = b.apply_changes(packet, peer=peer, secret=self.secret)
            self.assertGreater(result.cursor, after)
            self.assertEqual(
                b.apply_changes(packet, peer=peer, secret=self.secret),
                SyncResult(result.cursor),
            )
            return True

        # Partition node 2. Drop an acknowledgement and deliver a future packet first.
        future = devices[0].export_changes(after=1, secret=self.secret)
        with self.assertRaisesRegex(ValueError, "cursor"):
            devices[1].apply_changes(future, peer=devices[0].replica_id, secret=self.secret)
        while deliver(0, 1):
            pass
        events = [(i, t) for i in range(3) for t in range(6, 14)]
        rand.shuffle(events)
        published = 3
        for i, t in events:
            db = devices[i]
            key = db.remember(f"slot{i}-{t}", fact=f"slot{i}", observed_at=t)
            if db.get(key).current:
                db.publish([key])
                published += 1
            else:
                with self.assertRaisesRegex(ValueError, "superseded"):
                    db.publish([key])
                db.forget(key)
            if rand.random() < 0.5:
                deliver(0, 1)
            if rand.random() < 0.5:
                deliver(1, 0)
        for i, db in enumerate(devices):
            db.forget(2)
            db.close()
            devices[i] = connect(i)
        # Heal the partition, reorder independent routes, and retry every packet.
        while routes:
            route = rand.choice(routes)
            if not deliver(*route):
                routes.remove(route)
        winner = max(range(3), key=lambda i: devices[i].replica_id)
        for db in devices:
            self.assertEqual(db.search(fact="shared")[0].text, f"vote{winner}")
            for i in range(3):
                self.assertEqual(db.search(fact=f"slot{i}")[0].text, f"slot{i}-13")
            self.assertEqual(len(db.search(history=True, limit=100)), published)
            self.assertTrue(db.check_integrity())

    def test_full_during_sync_rolls_back_cursor_and_retries(self):
        with MemoryDB(":memory:") as source:
            source.publish(
                [source.remember("small"), source.remember("large", payload=bytes(700000))]
            )
            packet = source.export_changes(after=0, secret=self.secret)
            options = {"peer": source.replica_id, "secret": self.secret}
        path = self.root / "full.db"
        with MemoryDB(path) as target:
            target.set_storage_budget(512 * 1024)
            with self.assertRaises(CapacityError):
                target.apply_changes(packet, **options)
            self.assertFalse(target.search("small"))
        with MemoryDB(path) as target:
            self.assertEqual(target.sync_cursor(options["peer"]), 0)
            target.set_storage_budget(2 << 20)
            self.assertEqual(target.apply_changes(packet, **options), SyncResult(2, 2))
            self.assertTrue(target.check_integrity())

    def test_abrupt_exit_before_commit_and_before_acknowledgement(self):
        # A tiny cache forces dirty pages to spill to disk before commit. Leave
        # the hot rollback journal in place to model loss of volatile state.
        path = self.root / "target.db"
        with MemoryDB(path) as target:
            target.remember("anchor", pinned=True)
        with MemoryDB(":memory:") as source:
            source.publish(
                [source.remember("batch", payload=bytes(400000)), source.remember("tail")]
            )
            packet = source.export_changes(after=0, secret=self.secret)
            peer = source.replica_id
        script = """
import os,sys
from riemanndb import MemoryDB,sync
target=MemoryDB(sys.argv[1])
target._db.execute("PRAGMA cache_size=5")
contents=sys.stdin.buffer.read()
apply=sync.apply_entries
def interrupt(*args,**kwargs):
    result=apply(*args,**kwargs)
    os._exit(61)
if sys.argv[3]=="before":
    sync.apply_entries=interrupt
target.apply_changes(contents[32:],peer=sys.argv[2],secret=contents[:32])
os._exit(62)
"""
        for phase, code in (("before", 61), ("after", 62)):
            completed = subprocess.run(
                [sys.executable, "-c", script, str(path), peer, phase],
                input=self.secret + packet,
                timeout=30,
                check=False,
            )
            self.assertEqual(completed.returncode, code)
            if phase == "before":
                journal = Path(str(path) + "-journal").read_bytes()
                self.assertGreater(len(journal), 512)
                # Model a torn page in a disposable crash image. Only alter a
                # page with a saved pre-image in the first journal segment.
                sector = int.from_bytes(journal[20:24], "big")
                page = int.from_bytes(journal[24:28], "big")
                page_no = int.from_bytes(journal[sector : sector + 4], "big")
                self.assertGreaterEqual(page, 512)
                self.assertGreater(page_no, 0)
                image = bytearray(path.read_bytes())
                offset = (page_no - 1) * page + page // 2
                self.assertLess(offset + 127, len(image))
                image[offset : offset + 128] = bytes([0xA5]) * 128
                torn = self.root / "torn.db"
                torn.write_bytes(image)
                Path(str(torn) + "-journal").write_bytes(journal)
                with MemoryDB(torn) as recovered:
                    self.assertTrue(recovered.check_integrity())
                    self.assertEqual(recovered.get(1).text, "anchor")
                    self.assertEqual(recovered.sync_cursor(peer), 0)
                    self.assertEqual(recovered.stats()["records"], 1)
                self.assertEqual(
                    torn.read_bytes()[offset : offset + 128],
                    journal[sector + 4 + page // 2 : sector + 4 + page // 2 + 128],
                )
            with MemoryDB(path) as target:
                self.assertTrue(target.check_integrity())
                self.assertEqual(target.get(1).text, "anchor")
                self.assertEqual(target.sync_cursor(peer), 0 if phase == "before" else 2)
                self.assertEqual(target.stats()["records"], 1 if phase == "before" else 3)
                if phase == "after":
                    self.assertEqual(
                        target.apply_changes(packet, peer=peer, secret=self.secret),
                        SyncResult(2),
                    )
                    self.assertEqual(target.read_payload(2), bytes(400000))
