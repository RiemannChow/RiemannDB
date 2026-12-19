"""File-backed, bounded-cache ingestion and exact retrieval at device scale."""

import argparse
import json
import platform
import random
import sys
import tempfile
from pathlib import Path
from time import perf_counter

import riemanndb_native

from riemanndb import MemoryDB, Policy, ResourceLimits, __version__


def run(path, rows, dim, batch):
    rng = random.Random(42)
    limits = ResourceLimits(cache_bytes=16 << 20, database_bytes=8 << 30)
    report = {
        "version": __version__,
        "native": riemanndb_native.__version__,
        "system": platform.system(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "rows": rows,
        "dim": dim,
        "batch": batch,
        "seed": 42,
        "cache_target": limits.cache_bytes,
    }

    def observation(i):
        return {"text": "frame", "vector": memoryview(rng.randbytes(dim)), "observed_at": i}

    with MemoryDB(
        path,
        policy=Policy(budget_bytes=6 << 30),
        limits=limits,
        clock=lambda: 1,
        backend="rust",
    ) as db:
        start = perf_counter()
        for offset in range(0, rows, batch):
            if offset % (batch * 25) == 0:
                print(f"{offset}/{rows}", file=sys.stderr, flush=True)
            db.remember_many(observation(i) for i in range(offset, min(offset + batch, rows)))
        report["ingest_s"] = round(perf_counter() - start, 3)
        report["file_bytes"] = path.stat().st_size
        report["logical_bytes"] = db.stats()["used_bytes"]
    start = perf_counter()
    with MemoryDB(path, limits=limits, clock=lambda: 1, backend="rust") as db:
        report["reopen_ms"] = round((perf_counter() - start) * 1000, 3)
        assert db.stats()["records"] == rows
        for name, filters in [("recent", {"since": max(0, rows - 1000)}), ("full", {})]:
            samples = []
            for _ in range(5):
                q = memoryview(rng.randbytes(dim))
                start = perf_counter()
                hits = db.search(vector=q, reinforce=False, **filters)
                samples.append(round((perf_counter() - start) * 1000, 3))
                assert len(hits) == 10 and all(
                    m.observed_at >= filters.get("since", 0) for m in hits
                )
            report[name + "_ms"] = samples
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--dim", type=int, default=512)
    parser.add_argument("--batch", type=int, default=2000)
    args = parser.parse_args()
    if args.rows < 10 or args.batch < 1 or not 1 <= args.dim <= 16384:
        parser.error("require at least ten rows, a positive batch and 1..16384 dimensions")
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(Path(tmp) / "edge.db", **vars(args)), indent=2))
