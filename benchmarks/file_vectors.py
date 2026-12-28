"""File-backed retrieval benchmark. Requires NumPy and the native wheel."""

import argparse
import json
import tempfile
from pathlib import Path
from time import perf_counter

import numpy as np

from riemanndb import MemoryDB, Policy


def measure(path, cold, seed=42, queries=200):
    rng = np.random.default_rng(seed)
    centers = rng.normal(size=(32, 128))

    def sample(n):
        x = centers[rng.integers(32, size=n)] + rng.normal(size=(n, 128)) * 0.65
        return (x / np.linalg.norm(x, axis=1, keepdims=True)).astype("f")

    x, q = sample(10000), sample(queries + 10)
    scores = q[10:] @ x.T
    truth = np.argsort(-scores, axis=1)[:, :10]
    subset = np.argsort(-scores[:, ::10], axis=1)[:, :10] * 10
    del scores

    def connect():
        return MemoryDB(
            path,
            backend="rust",
            clock=lambda: 1800000000,
            policy=Policy(cold_after_s=0) if cold else None,
        )

    def query(db, v, ef=32, filtered=False, full=False):
        options = {
            "vector": v.tolist(),
            "episode": "0" if filtered else None,
            "limit": 10,
            "approximate": bool(ef),
            "ef_search": ef or 512,
        }
        if full:
            return [m.id - 1 for m in db.search(**options, reinforce=False)]
        return [i - 1 for i in db.search_ids(**options)]

    report = {"cold": cold, "seed": seed, "queries": queries}
    with connect() as db:
        start = perf_counter()
        for i in range(0, 10000, 500):
            db.remember_many(
                [
                    {"text": "frame", "episode": str(j % 10), "vector": x[j].tolist()}
                    for j in range(i, i + 500)
                ]
            )
        report["load"] = perf_counter() - start
        start = perf_counter()
        count = db.build_vector_index(persist=True)
        report["index"] = perf_counter() - start
        if count != 10000:
            raise RuntimeError("incomplete index")
        for name, ef, filtered, full in [
            ("id", 32, False, False),
            ("full", 32, False, True),
            ("id128", 128, False, False),
            ("exact", 0, False, False),
            ("filter", 32, True, False),
            ("filter_exact", 0, True, False),
        ]:
            for v in q[:10]:
                query(db, v, ef, filtered, full)
            times = []
            hits = []
            for v, ref in zip(q[10:], subset if filtered else truth):
                start = perf_counter()
                got = query(db, v, ef, filtered, full)
                times.append((perf_counter() - start) * 1000)
                if len(set(got)) != 10 or (filtered and any(i % 10 for i in got)):
                    raise RuntimeError("invalid result")
                hits.append(len(set(got) & set(ref)))
            report[name] = {
                "p": np.percentile(times, [50, 95, 99]).tolist(),
                "qps": queries * 1000 / sum(times),
                "recall": sum(hits) / (queries * 10),
                "ms": times,
                "hits": hits,
            }
    start = perf_counter()
    with connect() as db:
        db.load_vector_index()
        ids = query(db, q[10])
        report["reopen"] = perf_counter() - start
        report["first_hits"] = len(set(ids) & set(truth[0]))
    report["bytes"] = sum(p.stat().st_size for p in path.parent.iterdir() if p.is_file())
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cold", action="store_true")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--queries", type=int, default=200)
    args = parser.parse_args()
    if args.queries <= 0:
        parser.error("--queries must be positive")
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(measure(Path(tmp) / "frames.db", args.cold, args.seed, args.queries)))
