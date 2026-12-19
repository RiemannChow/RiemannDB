"""Check the two language editions, including their executable examples."""

import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout
from html import unescape
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from examples.home_robot import run
from riemanndb import MemoryDB

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
EDITIONS = [
    ("en", DOCS / "index.html", ROOT / "README.md", "Keys on the coffee table"),
    ("zh-CN", DOCS / "zh/index.html", ROOT / "README.zh-CN.md", "钥匙在客厅茶几上"),
]


class DocsTests(unittest.TestCase):
    def test_python_snippets(self):
        for lang, index, readme, expected in EDITIONS:
            page = index.read_text(encoding="utf-8")
            samples = re.findall(r'<code class="python">(.*?)</code>', page, re.DOTALL)
            self.assertEqual(len(samples), 12)
            markdown = readme.read_text(encoding="utf-8")
            samples.extend(re.findall(r"```python\n(.*?)```", markdown, re.DOTALL))
            self.assertEqual(len(samples), 14)
            for source in samples:
                if "encryption_key=" in source and not find_spec("cryptography"):
                    continue
                with (
                    self.subTest(language=lang, source=source),
                    tempfile.TemporaryDirectory() as temp,
                ):

                    def open_local(path, *, directory=temp, **options):
                        return MemoryDB(
                            path if path == ":memory:" else Path(directory) / path, **options
                        )

                    open_local.restore = MemoryDB.restore
                    open_local.open_profile = MemoryDB.open_profile
                    with (
                        patch("riemanndb.MemoryDB", open_local),
                        redirect_stdout(StringIO()) as out,
                    ):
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
                    if "answer" in namespace:
                        answer = namespace["answer"]
                        self.assertEqual(answer.value, "Table" if lang == "en" else "茶几")
                        self.assertEqual(len(answer.candidates[0].evidence), 2)
                    if "matches" in namespace:
                        self.assertEqual(namespace["matches"][0].id, 1)
                    if "hits" in namespace:
                        self.assertIn(expected, out.getvalue())
                    if "second" in namespace:
                        self.assertEqual(
                            [s.split()[-1] for s in out.getvalue().splitlines()],
                            ["False", "False", "True"],
                        )
                        self.assertIn(expected, out.getvalue())

    def test_local_assets_and_language_parity(self):
        ids = []
        for lang, index, readme, expected in EDITIONS:
            page = index.read_text(encoding="utf-8")
            self.assertIn(f'<html lang="{lang}">', page)
            self.assertIn(expected, readme.read_text(encoding="utf-8"))
            anchors = re.findall(r' id="([^"]+)"', page)
            self.assertEqual(len(set(anchors)), len(anchors))
            ids.append(anchors)
            other_index = next(entry[1] for entry in EDITIONS if entry[0] != lang)
            switch = re.search(r'href="([^"]+)" class="language"', page)[1]
            self.assertEqual((index.parent / switch).resolve(), other_index)
            for url in re.findall(r'(?:href|src)="([^"]+)"', page):
                if url.startswith("#"):
                    self.assertIn(url[1:], anchors)
                elif not url.startswith("https://"):
                    self.assertTrue((index.parent / url).is_file(), url)
            for svg in index.parent.glob("*.svg"):
                ET.parse(svg)
        self.assertEqual(ids[0], ids[1])

    def test_example_defaults_to_english(self):
        for lang, _, _, expected in EDITIONS:
            with tempfile.TemporaryDirectory() as temp, redirect_stdout(StringIO()) as out:
                path = Path(temp) / "robot.db"
                if lang == "en":
                    run(path)
                else:
                    run(path, "zh")
                self.assertIn(expected, out.getvalue())
