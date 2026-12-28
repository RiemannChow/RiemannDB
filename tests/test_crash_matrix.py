"""Exercise abrupt process exit with and without a committed transaction."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from riemanndb import MemoryDB

WRITER = """
import os, sys
from riemanndb import MemoryDB
db = MemoryDB(sys.argv[1])
assert db._db.execute("PRAGMA journal_mode=" + sys.argv[2]).fetchone()[0] == sys.argv[2]
db.remember("committed", vector=[1, 0], source="cam", event_id="1")
if sys.argv[3] == "dirty":
    db._db.execute("PRAGMA cache_size=5")
    db._db.execute("BEGIN IMMEDIATE")
    db._db.execute("UPDATE memories SET text='uncommitted' WHERE id=1")
    db._db.execute("CREATE TABLE scratch(data BLOB)")
    db._db.execute("INSERT INTO scratch VALUES(zeroblob(524288))")
os._exit(73)
"""


class CrashMatrix(unittest.TestCase):
    def test_reopen_and_replay(self):
        for journal in ("wal", "delete"):
            for phase in ("clean", "dirty"):
                with (
                    self.subTest(journal=journal, phase=phase),
                    tempfile.TemporaryDirectory() as d,
                ):
                    root = Path(d)
                    path = root / "live.db"
                    p = subprocess.run(
                        [sys.executable, "-c", WRITER, str(path), journal, phase], timeout=30
                    )
                    self.assertEqual(p.returncode, 73)
                    with MemoryDB(path) as db:
                        db.check_integrity()
                        self.assertEqual(db.get(1).text, "committed")
                        self.assertEqual(
                            db.remember("committed", vector=[1, 0], source="cam", event_id="1"),
                            1,
                        )
                        self.assertIsNone(
                            db._db.execute(
                                "SELECT 1 FROM sqlite_master WHERE name='scratch'"
                            ).fetchone()
                        )
                        db.backup(root / "snapshot.db")
                    MemoryDB.restore(root / "snapshot.db", root / "copy.db")
                    with MemoryDB(root / "copy.db") as recovered:
                        recovered.check_integrity()
                        self.assertEqual(recovered.search_ids("committed"), [1])
