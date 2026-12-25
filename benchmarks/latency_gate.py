"""Reproduce the 10k clustered Top-10 pilot workload. Requires NumPy and Rust."""

import json
import time

import numpy as np

from riemanndb import MemoryDB


def measure():
    rng = np.random.default_rng(42)
    centers = rng.normal(size=(32, 128))

    def sample(n):
        x = centers[rng.integers(32, size=n)] + rng.normal(size=(n, 128)) * 0.65
        return (x / np.linalg.norm(x, axis=1, keepdims=True)).astype("f")

    x, queries = sample(10000), sample(210)
    truth = np.argsort(-(queries[10:] @ x.T), axis=1)[:, :10] + 1
    results = {}
    with MemoryDB(":memory:", backend="rust", clock=lambda: 1800000000) as db:
        for v in x:
            db.remember("frame", vector=v.tolist())
        db.build_vector_index()
        for ef in (128, 32, 24, 16):
            for mode in ("search", "search_ids"):
                fn = getattr(db, mode)
                options = {"approximate": True, "ef_search": ef, "limit": 10}
                if mode == "search":
                    options["reinforce"] = False
                times = []
                hits = []
                for i, v in enumerate(queries):
                    start = time.perf_counter()
                    out = fn(vector=v.tolist(), **options)
                    ids = [m.id for m in out] if mode == "search" else out
                    elapsed = 1000 * (time.perf_counter() - start)
                    if i >= 10:
                        times.append(elapsed)
                        hits.append(len(set(ids) & set(truth[i - 10])))
                results[f"{mode}-{ef}"] = {
                    "p95_ms": float(np.percentile(times, 95)),
                    "p99_ms": float(np.percentile(times, 99)),
                    "qps": 200000 / sum(times),
                    "recall": sum(hits) / 2000,
                }
    return results


if __name__ == "__main__":
    result = measure()
    print(json.dumps(result, indent=2))
    if (
        result["search-32"]["p95_ms"] >= 1
        or result["search_ids-32"]["qps"] <= 2000
        or min(result[k]["recall"] for k in ("search-32", "search_ids-32")) < 0.95
    ):
        raise SystemExit(3)
