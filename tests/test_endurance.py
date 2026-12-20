import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from benchmarks.board_reports import verify
from riemanndb import MemoryDB, __version__, durability
from riemanndb.endurance import DURATIONS, main, run


class EnduranceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_real_clock_reopen_threshold_and_cleanup(self):
        checkpoints = []
        outcome = run(
            self.root,
            seconds=0.12,
            profile="generic",
            batch=2,
            hz=0,
            emit=checkpoints.append,
            checkpoint=0.05,
        )
        self.assertTrue(outcome["ok"])
        self.assertGreaterEqual(outcome["elapsed_s"], 0.12)
        self.assertEqual(outcome["rows"], 2 * outcome["commits"])
        self.assertFalse(outcome["board_matched"])
        self.assertEqual(checkpoints[-1]["rows"], outcome["rows"])
        with redirect_stdout(StringIO()) as stream:
            self.assertEqual(
                main(
                    ["--directory", str(self.root), "--seconds", "0.1", "--min-rows-s", "1e12"]
                ),
                3,
            )
        self.assertIn(
            "throughput", json.loads(stream.getvalue().splitlines()[-1])["violations"]
        )
        self.assertEqual(list(self.root.iterdir()), [])

    def test_witness_requires_another_boot_and_all_acknowledged_rows(self):
        path = self.root / "trial.db"
        receipts = []
        first = "11111111-1111-1111-1111-111111111111"
        second = "22222222-2222-2222-2222-222222222222"
        with patch.object(durability, "identity", return_value=first):
            durability.write(path, "jetson", 2, receipts.append)
            with self.assertRaises(FileExistsError):
                durability.write(path, "jetson", 1, receipts.append)
            with self.assertRaises(ValueError):
                durability.verify(path, "jetson", receipts[-1])
        with patch.object(durability, "identity", return_value=second):
            self.assertEqual(durability.verify(path, "jetson", receipts[0])["recovered"], 32)
            with MemoryDB(path) as db:
                db.forget(1)
            with self.assertRaises(RuntimeError):
                durability.verify(path, "jetson", receipts[-1])
        with (
            patch.object(durability, "detect_board", return_value="generic"),
            self.assertRaises(RuntimeError),
        ):
            durability.identity("jetson")

    def test_measure_wear_and_reject_reset(self):
        with patch("riemanndb.endurance.wear_value", side_effect=[100, 107]):
            report = run(
                self.root,
                seconds=0.05,
                hz=2,
                wear_counter="mock",
                max_wear_delta=5,
                production_retention=True,
            )
        self.assertEqual(report["violations"], ["wear"])
        self.assertTrue(report["production_retention"])
        with (
            patch("riemanndb.endurance.wear_value", side_effect=[100, 99]),
            self.assertRaises(ValueError),
        ):
            run(self.root, seconds=0.05, hz=2, wear_counter="mock")

    def test_duration_presets_and_board_gate(self):
        self.assertEqual(DURATIONS, {"24h": 86400, "72h": 259200, "7d": 604800})
        for duration in DURATIONS:
            with (
                patch("riemanndb.device.detect_board", return_value="generic"),
                redirect_stdout(StringIO()) as out,
            ):
                self.assertEqual(
                    main(
                        [
                            "--duration",
                            duration,
                            "--directory",
                            str(self.root),
                            "--profile",
                            "jetson",
                            "--require-board",
                        ]
                    ),
                    1,
                )
                self.assertEqual(json.loads(out.getvalue())["stage"], "failed")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_report_gate_rejects_simulation_truncation_and_missing_heartbeats(self):
        path = self.root / "example.jsonl"
        sample = {
            "stage": "checkpoint",
            "version": __version__,
            "target_s": 86400,
            "board_matched": True,
            "detected": "jetson",
            "profile": "jetson",
            "arch": "aarch64",
            "max_gap_s": 1,
        }
        rows = [{**sample, "elapsed_s": i, "rows": i * 8} for i in range(60, 86401, 60)]
        rows.append({**rows[-1], "stage": "complete", "ok": True, "violations": []})

        def write(records):
            path.write_text("".join(json.dumps(row) + "\n" for row in records))

        write(rows)
        self.assertEqual(verify(path, "jetson", "24h"), 86400 * 8)
        with self.assertRaises(KeyError):
            verify(path, "jetson", "24h", require_wear=True)
        write([{**row, "wear_start": 1, "wear_delta": 1, "max_wear_delta": 2} for row in rows])
        self.assertEqual(verify(path, "jetson", "24h", require_wear=True), 86400 * 8)
        for bad in (rows[:-1], rows[3:], [{**rows[0], "board_matched": False}, *rows[1:]]):
            write(bad)
            with self.assertRaises(ValueError):
                verify(path, "jetson", "24h")
