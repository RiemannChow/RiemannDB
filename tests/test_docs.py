"""Exercise the published examples without network, model or non-stdlib packages."""

import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout
from html import unescape
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from riemanndb import MemoryDB

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


class DocsTests(unittest.TestCase):
    def test_python_snippets(self):
        page = (DOCS / "index.html").read_text(encoding="utf-8")
        samples = re.findall(r'<code class="python">(.*?)</code>', page, re.DOTALL)
        self.assertEqual(len(samples), 4)
        markdown = (ROOT / "README.md").read_text(encoding="utf-8")
        samples.extend(re.findall(r"```python\n(.*?)```", markdown, re.DOTALL))
        with tempfile.TemporaryDirectory() as temp:

            def open_local(path, **options):
                return MemoryDB(Path(temp) / path, **options)

            for source in samples:
                with self.subTest(source=source), redirect_stdout(StringIO()) as out:
                    with patch("riemanndb.MemoryDB", open_local):
                        namespace = {}
                        exec(unescape(source), namespace)  # noqa: S102 - checked-in examples
                    if "on_frame" in namespace:
                        with MemoryDB(":memory:") as db:
                            namespace["on_frame"](
                                db, b"jpeg", "frame", [1, 2], (0, 0, 0), 10, "event"
                            )
                            self.assertEqual(
                                namespace["recall_image"](db, [1, 2], (0, 0, 0), 15), b"jpeg"
                            )
                    if "hits" in namespace:
                        self.assertIn("钥匙在客厅茶几上", out.getvalue())

    def test_local_assets(self):
        page = (DOCS / "index.html").read_text(encoding="utf-8")
        for url in re.findall(r'(?:href|src)="([^"]+)"', page):
            if url.startswith("#"):
                self.assertIn(f'id="{url[1:]}"', page)
            elif not url.startswith("https://"):
                self.assertTrue((DOCS / url).is_file(), url)
        for svg in DOCS.glob("*.svg"):
            ET.parse(svg)
