import unittest
from benchmarks.board_report import validate


class ReportTests(unittest.TestCase):
    def test_strict_evidence(self):
        # Generated fixtures only. No hardware claim.
        row = dict(
            profile="jetson",
            detected="jetson",
            board_matched=True,
            arch="aarch64",
            production_retention=True,
            version="test",
            backend="rust",
            target_s=259200,
            rows_s=12,
            worst_sample_p99_ms=7,
            max_gap_s=1,
            peak_sampled_page_bytes=4096,
        )
        records = [dict(row, elapsed_s=i, stage="checkpoint") for i in range(60, 259201, 60)]
        records.append(dict(row, elapsed_s=259200, stage="complete", ok=True, violations=[]))
        power = dict(seconds=259200, samples=259200, mean_input_mw=1000, peak_system_ram_mb=512)
        self.assertIn("SDK", validate(records, power))
        with self.assertRaises(ValueError):
            validate(records)
        with self.assertRaises(ValueError):
            validate(records[4:], power)
        records[0]["board_matched"] = False
        with self.assertRaises(ValueError):
            validate(records, power)
