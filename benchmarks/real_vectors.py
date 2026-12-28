"""Benchmark sklearn digits or local train/test HDF5 embeddings against cosine truth."""

import argparse
import json
import tempfile
from pathlib import Path
from time import perf_counter

import numpy as np

from riemanndb import MemoryDB, Policy


def measure(train, test, ef):
    def unit(matrix):
        matrix = np.asarray(matrix, dtype=np.float32)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        if not np.all(np.isfinite(norms) & (norms > 0)):
            raise ValueError("invalid vector norm")
        return matrix / norms

    x, q = unit(train), unit(test)
    if len(x) < 10 or len(q) < 2 or x.shape[1] != q.shape[1]:
        raise ValueError("need 10+ corpus rows and 2+ matching queries")
    # Recompute cosine truth even for HDF5 files distributed with L2 labels.
    refs = []
    for i in range(0, len(q), 8):
        scores = q[i : i + 8] @ x.T
        refs.extend([set(np.argpartition(-row, 9)[:10] + 1) for row in scores])
    with (
        tempfile.TemporaryDirectory() as tmp,
        MemoryDB(
            Path(tmp) / "real.db",
            backend="rust",
            policy=Policy(budget_bytes=len(x) * (1024 + x.shape[1] * 4)),
            clock=lambda: 1800000000,
        ) as db,
    ):
        for i in range(0, len(x), 500):
            db.remember_many([{"text": "sample", "vector": v.tolist()} for v in x[i : i + 500]])
        if db.build_vector_index() != len(x):
            raise RuntimeError("incomplete index")

        def query(v):
            return db.search_ids(vector=v.tolist(), approximate=True, ef_search=ef, limit=10)

        for v in q[:10]:
            query(v)
        times, hits = [], []
        for v, ref in zip(q, refs):
            start = perf_counter()
            ids = query(v)
            times.append((perf_counter() - start) * 1000)
            if len(set(ids)) != 10:
                raise RuntimeError("incomplete results")
            hits.append(len(ref.intersection(ids)))
        return {
            "rows": len(x),
            "dim": x.shape[1],
            "queries": len(q),
            "ef": ef,
            "qps": 1000 * len(q) / sum(times),
            "p95_ms": float(np.percentile(times, 95)),
            "recall": sum(hits) / (10 * len(q)),
            "hits": hits,
            "ms": times,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hdf5", type=Path)
    parser.add_argument("--ef", type=int, default=128)
    parser.add_argument("--queries", type=int, default=200)
    args = parser.parse_args()
    if args.queries < 2:
        parser.error("need at least 2 queries")
    if args.hdf5:
        import h5py

        with h5py.File(args.hdf5, "r") as data:
            result = measure(data["train"][:], data["test"][: args.queries], args.ef)
        result["dataset"] = args.hdf5.name
    else:
        from sklearn.datasets import load_digits

        x = load_digits().data
        result = measure(x[:1500], x[1500 : 1500 + args.queries], args.ef)
        result["dataset"] = "sklearn-digits"
    print(json.dumps(result))
