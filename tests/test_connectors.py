import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from riemanndb import MemoryDB
from riemanndb.agent import lookup
from riemanndb.connectors import Encoder, describe, transcribe


class Connectors(unittest.TestCase):
    def test_cross_modal(self):
        encoder = Encoder("clip-v1", lambda text: [1, 0], lambda data: [1, 0])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "robot.db"
            with MemoryDB(path) as db:
                key = encoder.remember(db, "keys", modality="image", payload=b"sample")
                db.remember("other", vector=[1, 0], space="other")
                self.assertEqual(
                    [key], [r.id for r in encoder.search(db, "keyring", reinforce=False)]
                )
            self.assertEqual(lookup(path, None, "keys", 1)[0]["id"], key)
            with self.assertRaises(ValueError):
                lookup(path, None, "keys", 26)
            with MemoryDB(path, read_only=True) as db:
                self.assertEqual(db.search("keys")[0].hits, 0)

    def test_inference_contracts(self):
        model = SimpleNamespace(
            transcribe=lambda audio: ([SimpleNamespace(text=" hello")], None)
        )
        self.assertEqual(transcribe(model, b""), "hello")
        self.assertEqual(
            describe(lambda **kw: [{"generated_text": "door"}], None, "what?"), "door"
        )

    def test_audit(self):
        import contextlib
        import io
        import json

        from riemanndb.admin import main

        events = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sensitive.db"
            with MemoryDB(path) as db:
                db.remember("private")
            with contextlib.redirect_stderr(events), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--audit", "status", str(path)]), 0)
        self.assertNotIn("private", events.getvalue())
        self.assertNotIn("sensitive", events.getvalue())
        self.assertEqual(
            [json.loads(line)["stage"] for line in events.getvalue().splitlines()],
            ["start", "finish"],
        )
