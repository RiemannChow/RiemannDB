import json
import re
import unittest
from pathlib import Path

import riemanndb
from tests.test_contract import contract


class Versions(unittest.TestCase):
    def test_release_versions(self):
        root = Path(__file__).resolve().parents[1]
        version = riemanndb.__version__
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        for file in ("pyproject.toml", "native/pyproject.toml", "native/Cargo.toml"):
            text = (root / file).read_text()
            self.assertEqual(re.search(r'^version = "([^"]+)"', text, re.M)[1], version)

    def test_v2_contract(self):
        baseline = json.loads(Path(__file__).with_name("api-v2.json").read_text())
        actual = contract()
        for key, value in baseline.items():
            self.assertEqual(value, actual[key], key)
