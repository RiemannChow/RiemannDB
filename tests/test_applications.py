import tempfile
import unittest
from pathlib import Path

from examples.applications import APPS


class Applications(unittest.TestCase):
    def test_examples(self):
        expected = {
            "home": "keys on desk",
            "assistant": "Offer coffee",
            "rag": "[2] Reset switch is blue",
            "replay": "frame 1, frame 2, frame 3",
            "ros": "/camera/image/compressed",
        }
        with tempfile.TemporaryDirectory() as d:
            for name, value in expected.items():
                with self.subTest(app=name):
                    self.assertEqual(APPS[name](Path(d) / (name + ".db")), value)
