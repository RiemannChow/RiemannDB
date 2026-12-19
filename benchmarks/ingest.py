"""Compare saturated single writes and atomic batches using the same storage profile."""

import argparse
import json
from pathlib import Path

from riemanndb.endurance import run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--batches", nargs="+", type=int, default=[1, 16, 64])
    parser.add_argument("--payload-bytes", type=int, default=1024)
    parser.add_argument("--min-rows-s", type=float)
    parser.add_argument("--max-p99-ms", type=float)
    args = vars(parser.parse_args())
    batches = args.pop("batches")
    results = [run(**args, batch=batch, hz=0) for batch in batches]
    print(json.dumps(results, indent=2))
    return 0 if all(record["ok"] for record in results) else 3


if __name__ == "__main__":
    raise SystemExit(main())
