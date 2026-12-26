import tempfile
import unittest
from pathlib import Path

from riemanndb import MemoryDB, Policy


class ScanBufferTests(unittest.TestCase):
    def test_invalidation(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "data.db"
            t = [100]
            with MemoryDB(path, clock=lambda: t[0], policy=Policy(half_life_s=1)) as db:
                a = db.remember("one", vector=[1, 0])

                def ids():
                    return db.search_ids(vector=[1, 0])

                self.assertEqual(ids(), [a])
                with MemoryDB(path, clock=lambda: t[0]) as other:
                    b = other.remember("two", vector=[0, 1])
                self.assertEqual(ids(), [a, b])
                db.forget(a)
                self.assertEqual(ids(), [b])
                t[0] += 100
                self.assertEqual(ids(), [])
                t[0] = 100
                self.assertEqual(ids(), [b])

    def test_episodes_are_isolated(self):
        with MemoryDB(":memory:") as db:
            a = db.remember("a", episode="a", vector=[1, 0])
            b = db.remember("b", episode="b", vector=[0, 1])
            for episode, expected in [("a", [a]), ("b", [b]), ("gone", [])]:
                self.assertEqual(db.search_ids(vector=[1, 0], episode=episode), expected)
