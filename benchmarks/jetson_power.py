"""Record tegrastats alongside strict on-device endurance logs."""

import argparse
import json
import platform
import re
import subprocess
import time
from pathlib import Path

from riemanndb.device import detect_board
from riemanndb.endurance import run


def sample(line):
    ram = re.search(r"RAM\s+(\d+)/(\d+)MB", line)
    power = re.search(r"\b(?:VDD_IN|POM_5V_IN)\s+(\d+)(?:mW)?/", line)
    if not ram or not power:
        raise ValueError("missing system RAM or input rail in tegrastats")
    return int(ram[1]), int(power[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--seconds", type=int, default=86400)
    args = parser.parse_args()
    if detect_board() != "jetson" or platform.machine().lower() not in ("arm64", "aarch64"):
        parser.error("requires a physical ARM64 Jetson")
    if args.seconds < 10:
        parser.error("at least ten seconds required")
    root = args.directory
    root.mkdir(exist_ok=False)
    with (root / "power.log").open("w") as out, (root / "endurance.jsonl").open("w") as log:
        proc = subprocess.Popen(["tegrastats", "--interval", "1000"], stdout=out)
        start = time.monotonic()
        try:

            def emit(event):
                if proc.poll() is not None:
                    raise RuntimeError("tegrastats stopped")
                print(json.dumps(event), file=log, flush=True)

            result = run(
                root,
                seconds=args.seconds,
                profile="jetson",
                require_board=True,
                emit=emit,
                production_retention=True,
            )
            emit(result)
            if not result["ok"]:
                raise SystemExit(3)
        finally:
            proc.terminate()
            proc.wait()
    elapsed = time.monotonic() - start
    count = total = peak = 0
    with (root / "power.log").open() as lines:
        for line in lines:
            ram, mw = sample(line)
            count += 1
            total += mw
            peak = max(peak, ram)
    if count < elapsed * 0.9:
        raise RuntimeError("incomplete power samples")
    print(
        json.dumps(
            {
                "seconds": elapsed,
                "samples": count,
                "peak_system_ram_mb": peak,
                "mean_input_mw": total / count,
            }
        )
    )


if __name__ == "__main__":
    main()
