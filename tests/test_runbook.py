import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

from riemanndb import MemoryDB
from riemanndb.admin import main


class RestoreDrill(unittest.TestCase):
    def test_documented_commands(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp, patch("sys.argv", ["riemanndb-admin"]):
            with MemoryDB(Path(temp) / "robot.db") as db:
                db.remember("probe")
            page = (root / "docs/index.html").read_text()
            block = (
                page.split("Deployment and rollback drill")[1]
                .split("<pre><code>")[1]
                .split("</code>")[0]
            )
            out = StringIO()
            for line in block.splitlines():
                args = [
                    str(Path(temp) / arg) if arg.endswith(".db") or arg == "." else arg
                    for arg in line.split()[1:]
                ]
                with redirect_stdout(out), redirect_stderr(out):
                    self.assertEqual(main(args), 0)
            with MemoryDB(Path(temp) / "candidate.db", read_only=True) as db:
                self.assertEqual(db.get(1).text, "probe")
