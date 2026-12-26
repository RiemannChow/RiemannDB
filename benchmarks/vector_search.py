"""Reproducible end-to-end Top-K latency and recall, no network or model required."""

import argparse
import json
import math
import platform
import random
import sqlite3
import statistics
import tempfile
from pathlib import Path
from time import perf_counter

from riemanndb import MemoryDB, Policy, __version__


def run(path: Path, args):
    rng = random.Random(args.seed)

    def sample():
        return [rng.gauss(0, 1) for _ in range(args.dim)]

    centers = [sample() for _ in range(32)]

    def vector():
        if args.dataset == "uniform":
            # A normalized isotropic Gaussian is uniform on the unit sphere.
            return sample()
        return [x + 0.65 * y for x, y in zip(rng.choice(centers), sample())]

    def clock():
        return 1_800_000_000

    result = {
        "version": __version__,
        "system": platform.system(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        **vars(args),
    }
    # Use a file-backed snapshot for every measured mode, omitting fsync per
    # fixture row. Do not interpret fixture generation as a write benchmark.
    with MemoryDB(
        ":memory:", clock=clock, policy=Policy(budget_bytes=args.rows * (args.dim * 4 + 1024))
    ) as db:
        for i in range(args.rows):
            db.remember("item", vector=vector(), observed_at=i)
        assert db.stats()["records"] == args.rows
        db.backup(path)
    queries = [vector() for _ in range(args.queries)]
    result["db_bytes"] = path.stat().st_size

    def measure(db, approximate=False):
        def query(q):
            return [
                m.id
                for m in db.search(
                    vector=q,
                    limit=args.k,
                    reinforce=False,
                    approximate=approximate,
                    ef_search=args.ef,
                )
            ]

        query(queries[0])
        times = []
        ids = []
        for q in queries:
            start = perf_counter()
            ids.append(query(q))
            times.append(1000 * (perf_counter() - start))
        times.sort()
        return ids, {
            "p99_ms": round(times[math.ceil(0.99 * len(times)) - 1], 3),
            "median_ms": round(statistics.median(times), 3),
            "p95_ms": round(times[math.ceil(0.95 * len(times)) - 1], 3),
        }

    with MemoryDB(path, clock=clock, backend="python") as db:
        exact, result["python_exact"] = measure(db)
    with MemoryDB(path, clock=clock, backend="rust") as db:
        rust, result["rust_exact"] = measure(db)
        if rust != exact:
            raise AssertionError("exact backends disagree on reference rankings")
        start = perf_counter()
        count = db.build_vector_index()
        assert count == args.rows
        result["build_s"] = round(perf_counter() - start, 3)
        approx, result["hnsw"] = measure(db, True)
        result["recall_at_k"] = statistics.mean(
            len(set(want) & set(got)) / args.k for want, got in zip(exact, approx)
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-recall", type=float, default=0.0)
    parser.add_argument("--max-p99-ms", type=float)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--dim", type=int, default=512)
    parser.add_argument("--queries", type=int, default=20)
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--ef", type=int, default=512)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--dataset", choices=["clustered", "uniform"], default="clustered")
    args = parser.parse_args()
    if (
        not 0 < args.k <= args.ef < args.rows
        or args.ef > 768
        or not 0 <= args.min_recall <= 1
        or (args.max_p99_ms is not None and not 0 < args.max_p99_ms < math.inf)
        or args.queries < 1
        or not 1 <= args.dim <= 16384
    ):
        parser.error(
            "require 0 < k <= ef <= 768, rows > ef, 1-16384 dimensions and positive queries"
        )
    with tempfile.TemporaryDirectory() as tmp:
        report = run(Path(tmp) / "vectors.db", args)
        report["passed"] = report["recall_at_k"] >= args.min_recall and (
            args.max_p99_ms is None or report["hnsw"]["p99_ms"] <= args.max_p99_ms
        )
        print(json.dumps(report, indent=2))
        if not report["passed"]:
            raise SystemExit(3)
