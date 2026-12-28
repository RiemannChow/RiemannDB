import unittest

from benchmarks.render_pages import ROOT, metrics, update


class BenchmarkPagesTests(unittest.TestCase):
    def test_editions_agree_after_rendering(self):
        pages = []
        for zh, name in [(False, "docs/index.html"), (True, "docs/zh/index.html")]:
            page = update((ROOT / name).read_text(), zh)
            self.assertEqual(update(page, zh), page)
            pages.append(
                page.split('id="benchmarks"')[1].split("<tbody>")[1].split("</tbody>")[0]
            )
        self.assertEqual(*pages)
        self.assertIn("benchmarks/results/", pages[0])

    def test_reject_invalid_capture(self):
        sample = {"ms": [1, 1], "hits": [10, 9], "qps": 1000, "p": [1, 1], "recall": 0.95}
        self.assertEqual(metrics(sample, 2), (1000, 1, 0.95))
        for field, value in [("qps", 2000), ("hits", [11, 8]), ("ms", [1]), ("ms", [0, 2])]:
            with self.assertRaises(ValueError):
                metrics({**sample, field: value}, 2)
