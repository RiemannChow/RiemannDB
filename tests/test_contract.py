"""Compatibility gates for the v1 Python surface and on-disk rollout."""

import inspect
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import riemanndb
from riemanndb import FORMAT_VERSION, MemoryDB, schema
from riemanndb.acceptance import main as acceptance
from riemanndb.admin import main as admin


def _parameters(callable_object):
    sig = inspect.signature(callable_object)
    # Compare call syntax and defaults independently of the interpreter's
    # representation of deferred annotations.
    args = [
        param.replace(annotation=inspect.Parameter.empty) for param in sig.parameters.values()
    ]
    return str(sig.replace(parameters=args, return_annotation=inspect.Signature.empty)).replace(
        "<built-in function time>", "time.time"
    )


def contract():
    result = {}
    for name in sorted(riemanndb.__all__):
        obj = getattr(riemanndb, name)
        if not inspect.isclass(obj):
            result[name] = obj
        elif issubclass(obj, Exception):
            result[name] = obj.__base__.__name__
        else:
            result[name] = _parameters(obj)
            for method, value in inspect.getmembers(obj):
                if not method.startswith("_"):
                    if isinstance(value, property):
                        result[name + "." + method] = "property"
                    elif callable(value):
                        result[name + "." + method] = _parameters(value)
    return result


class ContractTests(unittest.TestCase):
    def test_public_contract(self):
        expected = json.loads(Path(__file__).with_name("api-v1.json").read_text())
        actual = contract()
        for name, signature in expected.items():
            with self.subTest(member=name):
                self.assertEqual(actual[name], signature)
        self.assertEqual(riemanndb.__version__.split(".")[0], "2")

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.old = self.root / "old.db"
        self.new = self.root / "new.db"

    def legacy(self):
        with closing(sqlite3.connect(self.old)) as db:
            for statement in schema.SCHEMA:
                db.execute(statement)
            db.execute("INSERT INTO config(id,policy) VALUES(1,'{}')")
            db.execute("PRAGMA user_version=1")
            db.commit()

    def test_upgrade_is_opt_out_and_copy_is_verified(self):
        self.legacy()
        before = self.old.read_bytes()
        with self.assertRaisesRegex(ValueError, "unsupported schema"):
            MemoryDB(self.old, auto_migrate=False)
        with self.assertRaises(TypeError):
            MemoryDB(self.old, auto_migrate=None)
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(admin(["upgrade", str(self.old), str(self.new)]), 0)
        self.assertTrue(json.loads(out.getvalue())["ok"])
        with MemoryDB(self.new, auto_migrate=False) as current:
            self.assertEqual(current.health_check()["schema_version"], FORMAT_VERSION)
            current.check_integrity()
        with self.assertRaises(FileExistsError):
            MemoryDB.upgrade(self.old, self.new)
        self.assertEqual(before, self.old.read_bytes())

    def test_interrupted_upgrade_and_newer_format_leave_no_output(self):
        self.legacy()
        before = self.old.read_bytes()
        with (
            patch("riemanndb.recovery.check", side_effect=RuntimeError("stop")),
            self.assertRaises(RuntimeError),
        ):
            MemoryDB.upgrade(self.old, self.new)
        self.assertEqual(before, self.old.read_bytes())
        self.assertEqual(list(self.root.iterdir()), [self.old])
        with closing(sqlite3.connect(self.old)) as db:
            db.execute("PRAGMA user_version=999")
        future = self.old.read_bytes()
        with self.assertRaises(ValueError):
            MemoryDB.upgrade(self.old, self.new)
        with self.assertRaises(ValueError):
            MemoryDB(self.old)
        self.assertFalse(self.new.exists())
        self.assertEqual(future, self.old.read_bytes())

    def test_acceptance_is_disposable_and_budgeted(self):
        self.old.write_bytes(b"untouched")
        for flags, status in [
            ([], 0),
            (["--max-write-ms", "0.000001"], 3),
            (["--cycles", "0"], 1),
        ]:
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(
                    acceptance(
                        [
                            "--directory",
                            str(self.root),
                            "--cycles",
                            "2",
                            "--backend",
                            "python",
                            *flags,
                        ]
                    ),
                    status,
                )
            report = json.loads(out.getvalue())
            self.assertEqual(report["ok"], status == 0)
            if status == 3:
                self.assertIn("write_p95_ms", report["over_budget"])
            self.assertEqual(list(self.root.iterdir()), [self.old])
            self.assertEqual(self.old.read_bytes(), b"untouched")
