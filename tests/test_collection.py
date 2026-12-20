import secrets
import unittest
from contextlib import ExitStack

from riemanndb import MemoryDB, Policy


class Collection(unittest.TestCase):
    def test_reclaim_only_confirmed_markers_and_reject_stale_resume(self):
        for chunked in (False, True):
            with self.subTest(chunked=chunked), ExitStack() as stack:
                a, b, c, new = [stack.enter_context(MemoryDB(":memory:")) for _ in range(4)]
                secret = secrets.token_bytes(32)
                for client in (b, c):
                    a.acknowledge(client.replica_id, 0)
                keep = a.remember("keep")
                drop = a.remember("drop")
                a.publish([keep, drop])
                for client in (b, c):
                    client.apply_changes(
                        a.export_changes(after=0, secret=secret),
                        peer=a.replica_id,
                        secret=secret,
                    )
                a.forget(drop)
                result = b.apply_changes(
                    a.export_changes(after=2, secret=secret), peer=a.replica_id, secret=secret
                )
                a.acknowledge(b.replica_id, result.cursor)
                self.assertEqual(a.govern_storage()["withdrawals"], 0)
                a.retire_receiver(c.replica_id)
                self.assertEqual(a.govern_storage()["withdrawals"], 1)
                self.assertEqual(a.storage_report()["withdrawal_markers"], 0)
                with self.assertRaises(ValueError):
                    a.acknowledge(c.replica_id, 3)
                with self.assertRaises(ValueError):
                    a.acknowledge(b.replica_id, 4)
                with self.assertRaises(ValueError):
                    a.acknowledge(b.replica_id, 2)
                for db in (c, new):
                    for _ in range(2):
                        opts = {"after": db.sync_cursor(a.replica_id), "secret": secret}
                        data = (
                            a.export_chunks(**opts)
                            if chunked
                            else a.export_changes(**opts, limit=1)
                        )
                        apply = db.apply_chunks if chunked else db.apply_changes
                        if db is c:
                            with self.assertRaisesRegex(ValueError, "reseed"):
                                apply(data, peer=a.replica_id, secret=secret)
                            self.assertEqual(db.sync_cursor(a.replica_id), 2)
                            break
                        apply(data, peer=a.replica_id, secret=secret)
                self.assertEqual(new.sync_cursor(a.replica_id), 3)
                self.assertEqual([m.text for m in new.search()], ["keep"])
                self.assertTrue(a.check_integrity())

    def test_forecast_reserves_retry_window_and_fact_cutoffs(self):
        now = 100
        with MemoryDB(":memory:", policy=Policy(retry_window_s=5), clock=lambda: now) as db:
            db.set_storage_budget(1 << 20, reserve_bytes=65536)
            sample = db.storage_forecast()
            peer = "a" * 32
            db.acknowledge(peer, 0)
            for t in range(2):
                i = db.remember(str(t), fact="cup", observed_at=t, event_id=str(t))
                db.publish([i])
                db.forget(i)
            db.acknowledge(peer, 4)
            self.assertEqual(db.govern_storage()["withdrawals"], 1)
            self.assertEqual(db.storage_report()["withdrawal_markers"], 1)
            db.remember("data", payload=secrets.token_bytes(128 << 10))
            now += 4
            nxt = db.storage_forecast(sample)
            self.assertGreater(nxt["seconds_left"], 0)
            self.assertEqual(nxt["available"], (1 << 20) - 65536 - nxt["occupied"])
            self.assertEqual(db.govern_storage()["retries"], 0)
            now += 2
            self.assertEqual(db.govern_storage()["retries"], 2)
            self.assertTrue(db.check_integrity())
