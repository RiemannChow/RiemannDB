"""End-to-end file-backed Top-10 recall for one million clustered 128D vectors."""

import argparse
import json
import platform
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from riemanndb import MemoryDB, Policy


def measure(db, rows):
    rng = np.random.default_rng(42)
    centers = rng.normal(size=(32, 128))

    def sample(n):
        arr = centers[rng.integers(32, size=n)] + rng.normal(size=(n, 128)) * 0.65
        return (arr / np.linalg.norm(arr, axis=1, keepdims=True)).astype("f")

    q = sample(100)
    scores = np.full((100, 10), -np.inf)
    ids = np.full((100, 10), -1)
    start = time.monotonic()
    for i in range(0, rows, 2000):
        x = sample(min(2000, rows - i))
        keys = db.remember_many([{"text": "frame", "vector": v.tolist()} for v in x])
        pool = np.concatenate(
            [scores, q.astype("d") @ x.astype("d").T / np.linalg.norm(x.astype("d"), axis=1)],
            axis=1,
        )
        labels = np.concatenate([ids, np.broadcast_to(keys, (100, len(keys)))], axis=1)
        keep = np.argpartition(pool, -10, axis=1)[:, -10:]
        ids = np.take_along_axis(labels, keep, axis=1)
        scores = np.take_along_axis(pool, keep, axis=1)
        if (i + len(x)) % 50000 == 0:
            print("written", i + len(x), time.monotonic() - start, file=sys.stderr, flush=True)
    ready = time.monotonic()
    if db.build_vector_index() != rows:
        raise RuntimeError("incomplete graph")
    built = time.monotonic()
    results = {}
    for ef in (128, 512, 768):
        times = []
        hits = []
        for v, ref in zip(q, ids):
            t = time.monotonic()
            got = db.search(
                vector=v.tolist(), limit=10, approximate=True, reinforce=False, ef_search=ef
            )
            times.append((time.monotonic() - t) * 1000)
            hits.append(len({m.id for m in got} & set(ref)))
        results[ef] = {
            "p95_ms": float(np.percentile(times, 95)),
            "hits": hits,
            "recall": sum(hits) / 1000,
        }
    return {
        "rows": rows,
        "dim": 128,
        "platform": platform.platform(),
        "prepare_s": ready - start,
        "build_s": built - ready,
        "results": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1000000)
    args = parser.parse_args()
    if args.rows < 10:
        parser.error("at least ten rows required")
    with (
        tempfile.TemporaryDirectory() as root,
        MemoryDB(
            Path(root) / "frames.db",
            backend="rust",
            policy=Policy(budget_bytes=args.rows * 1024),
            clock=lambda: 1800000000,
        ) as db,
    ):
        report = measure(db, args.rows)
        print(json.dumps(report))
        if report["results"][768]["recall"] < 0.95:
            raise SystemExit(3)
