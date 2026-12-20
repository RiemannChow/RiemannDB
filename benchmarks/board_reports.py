"""Check complete real-device endurance logs for each requested board and duration."""

import argparse
import json
import math
from pathlib import Path

from riemanndb import __version__
from riemanndb.endurance import DURATIONS


def verify(path, board, duration, *, require_wear=False):
    wear = None
    delta = 0
    target = DURATIONS[duration]
    last_time = last_rows = 0
    complete = None
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            if (
                complete is not None
                or row["target_s"] != target
                or row["version"] != __version__
                or row["board_matched"] is not True
                or row["detected"] != board
                or row["profile"] != board
                or row["arch"] not in ("arm64", "aarch64")
            ):
                raise ValueError("wrong device, duration, version or trailing data")
            if require_wear:
                observed = row["wear_delta"]
                expected = row["wear_start"], row["max_wear_delta"]
                if (
                    any(type(n) is not int or n < 0 for n in (*expected, observed))
                    or (wear is not None and wear != expected)
                    or not delta <= observed <= expected[1]
                ):
                    raise ValueError("missing, regressing or excessive wear data")
                wear, delta = expected, observed
            elapsed = row["elapsed_s"]
            if (
                not math.isfinite(elapsed)
                or not 0 <= elapsed - last_time <= 120
                or not 0 <= row["max_gap_s"] <= 120
            ):
                raise ValueError("missing checkpoint or stalled writer")
            if row["stage"] == "checkpoint":
                if row["rows"] <= last_rows:
                    raise ValueError("no progress")
            elif row["stage"] == "complete" and last_rows > 0 and row["rows"] == last_rows:
                complete = row
            else:
                raise ValueError("missing checkpoint, failure or invalid stage")
            last_time, last_rows = elapsed, row["rows"]
    if (
        not complete
        or complete["ok"] is not True
        or complete["violations"]
        or last_time < target
    ):
        raise ValueError("incomplete or failed run")
    return last_rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--require-wear", action="store_true")
    args = parser.parse_args()
    results = {}
    for board in ("jetson", "raspberry-pi"):
        for duration in DURATIONS:
            name = f"{board}-{duration}.jsonl"
            try:
                rows = verify(
                    args.directory / name, board, duration, require_wear=args.require_wear
                )
            except (ValueError, KeyError, TypeError, OSError) as exc:
                results[name] = {"ok": False, "error": type(exc).__name__}
            else:
                results[name] = {"ok": True, "rows": rows}
    print(json.dumps(results, indent=2))
    return 0 if all(value["ok"] for value in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
