import unittest

from riemanndb import MemoryDB


class BatchTests(unittest.TestCase):
    def test_equivalence(self):
        batch = [{"text": "钥匙 keys", "vector": [1.0, i], "episode": "测试"} for i in range(9)]
        with (
            MemoryDB(":memory:", clock=lambda: 123) as db,
            MemoryDB(":memory:", clock=lambda: 123) as ref,
        ):
            ids = db.remember_many(batch)
            self.assertEqual(ids, [ref.remember(**row) for row in batch])
            self.assertEqual(db.stats(), ref.stats())
            self.assertEqual(db.search("keys"), ref.search("keys"))
            db.check_integrity()
            with self.assertRaises(ValueError):
                db.remember_many(batch + [{"text": "bad", "vector": [0, 0]}])
            self.assertEqual(db.stats(), ref.stats())

    def test_immediate_cold(self):
        from riemanndb import Policy

        with MemoryDB(":memory:", policy=Policy(cold_after_s=0)) as db:
            keys = db.remember_many([{"text": "frame", "vector": [1.0, i]} for i in range(20)])
            self.assertTrue(all(db.get(key).cold for key in keys))
            db.check_integrity()
