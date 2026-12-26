"""File-backed concurrent readers and one batch writer on separate connections."""

import argparse
import json
import math
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from riemanndb import MemoryDB


def run(readers=4, operations=100, initial=1000):
    def batch(start, count):
        return [
            {"text": "camera", "vector": [1.0, float(i % 101)]}
            for i in range(start, start + count)
        ]

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "load.db"
        with MemoryDB(path) as db:
            mode = db._db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if mode.lower() != "wal":
                raise RuntimeError("WAL unavailable")
            db.remember_many(batch(0, initial))
        barrier = threading.Barrier(readers + 1, timeout=60)

        def worker(writer):
            with MemoryDB(path, read_only=not writer) as db:
                barrier.wait()
                start = perf_counter()
                times = []
                for i in range(operations):
                    t = perf_counter()
                    if writer:
                        db.remember_many(batch(initial + 8 * i, 8))
                    else:
                        ids = db.search_ids(vector=[1.0, float(i % 101)])
                        if len(set(ids)) != 10:
                            raise RuntimeError("incomplete result")
                    times.append((perf_counter() - t) * 1000)
                return start, perf_counter(), times

        with ThreadPoolExecutor(max_workers=readers + 1) as pool:
            results = list(pool.map(worker, [True] + [False] * readers))
        with MemoryDB(path) as db:
            db.check_integrity()
            if db.stats()["records"] != initial + 8 * operations:
                raise RuntimeError("record count mismatch")
        elapsed = max(r[1] for r in results) - min(r[0] for r in results)

        def p95(values):
            return sorted(values)[math.ceil(len(values) * 0.95) - 1]

        return {
            "backend": db.backend,
            "readers": readers,
            "reads": readers * operations,
            "written": operations * 8,
            "initial": initial,
            "seconds": elapsed,
            "read_p95_ms": p95([t for r in results[1:] for t in r[2]]),
            "batch_write_p95_ms": p95(results[0][2]),
            "reads_per_wall_second": readers * operations / elapsed,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--readers", type=int, default=4)
    parser.add_argument("--operations", type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.readers <= 32 or args.operations < 1:
        parser.error("expected 1..32 readers and positive operations")
    print(json.dumps(run(**vars(args))))
