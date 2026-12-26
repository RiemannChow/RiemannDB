import unittest

from benchmarks.concurrent_vectors import run


class ConcurrentTests(unittest.TestCase):
    def test_separate_connections(self):
        result = run(readers=2, operations=3, initial=50)
        self.assertEqual(result["reads"], 6)
        self.assertEqual(result["written"], 24)
