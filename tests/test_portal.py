import re
import unittest
from pathlib import Path


class Portal(unittest.TestCase):
    def test_local_destinations(self):
        for root in ("docs", "docs/zh"):
            folder=Path(__file__).resolve().parents[1]/root
            page=(folder/"guide.html").read_text()
            for link in re.findall(r'href="([^"]+)"',page):
                if link.startswith("https://"):
                    continue
                file,_,anchor=link.partition("#")
                target=folder/file
                self.assertTrue(target.is_file(),link)
                if anchor:
                    self.assertIn(f'id="{anchor}"',target.read_text())
