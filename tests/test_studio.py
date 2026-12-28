import json
import tempfile
import threading
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from riemanndb import MemoryDB
from riemanndb.studio import media, server, timeline


class Studio(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "one.db"
        with MemoryDB(self.path) as db:
            db.remember(
                "钥匙 门", observed_at=3, vector=[1, 0], fact="keys", position=(1, 2, 3)
            )
            db.remember("钥匙 桌", observed_at=2, fact="keys")
            db.remember("picture", observed_at=1, modality="image", payload=b"\xff\xd8\xfftest")

    def test_page(self):
        with MemoryDB(self.path, read_only=True) as db:
            items = timeline(db, {"q": "钥匙", "fact": "keys"})["items"]
            self.assertEqual([i["current"] for i in items], [True, False])
            self.assertEqual(timeline(db, {"q": "桌"})["items"][0]["id"], 2)
            self.assertFalse(timeline(db, {"offset": "100"})["more"])
            with self.assertRaises(ValueError):
                timeline(db, {"offset": "-1"})
        with self.assertRaises(KeyError):
            media(b"<html>")

    def test_routes(self):
        http, url = server([self.path])
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        prefix = urlsplit(url).path

        def get(route, base=prefix, headers=None):
            conn = HTTPConnection(*http.server_address, timeout=5)
            try:
                conn.request("GET", base + route, headers=headers or {})
                response = conn.getresponse()
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                return response.status, response.read()
            finally:
                conn.close()

        with closing(HTTPConnection(*http.server_address, timeout=5)) as conn:
            conn.request(
                "POST",
                prefix + "vector",
                json.dumps({"robot": 0, "space": "default", "vector": [1, 0]}),
                {"Content-Type": "application/json"},
            )
            self.assertEqual(json.loads(conn.getresponse().read())["ids"], [1])

        for name in ("", "studio.js", "studio.css"):
            self.assertEqual(get(name)[0], 200)
        self.assertEqual(get("timeline", "/")[0], 404)
        self.assertEqual(get("timeline", headers={"Host": "example.org"})[0], 404)
        self.assertEqual(get("timeline?robot=-1")[0], 404)
        self.assertEqual(get("media?id=3")[1], b"\xff\xd8\xfftest")
        self.assertEqual(get("media?id=2")[0], 404)
        self.assertEqual(get("detail?id=999")[0], 404)
        result = json.loads(get("timeline?" + urlencode({"q": "钥匙"}))[1])
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(json.loads(get("detail?id=1")[1])["trace"][0]["id"], 1)
        with MemoryDB(self.path, read_only=True) as db:
            self.assertEqual(db.get(1).hits, 0)
