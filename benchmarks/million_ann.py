"""Native graph recall against a streaming, exhaustive NumPy reference."""

import argparse
import json
import platform
import sys
import time

import numpy as np
import riemanndb_native as native


def run(rows, dim, queries, ef):
    rng = np.random.default_rng(42)

    def vectors(n):
        x = rng.standard_normal((n, dim)).astype("f")
        return x / np.linalg.norm(x, axis=1, keepdims=True)

    q = vectors(queries)
    graph = native.Hnsw(dim)
    scores = np.full((queries, 10), -np.inf)
    ids = np.full((queries, 10), -1)
    start = time.monotonic()
    for i in range(0, rows, 5000):
        x = vectors(min(5000, rows - i))
        graph.extend([(i + j, v.tobytes()) for j, v in enumerate(x)])
        pool = np.concatenate(
            [scores, q.astype("d") @ x.astype("d").T / np.linalg.norm(x.astype("d"), axis=1)],
            axis=1,
        )
        indices = np.concatenate(
            [ids, np.broadcast_to(np.arange(i, i + len(x)), (queries, len(x)))], axis=1
        )
        keep = np.argpartition(pool, -10, axis=1)[:, -10:]
        ids = np.take_along_axis(indices, keep, axis=1)
        scores = np.take_along_axis(pool, keep, axis=1)
        if (i + len(x)) % 50000 == 0:
            print(i + len(x), round(time.monotonic() - start, 1), flush=True, file=sys.stderr)
    hits = [
        len(set(graph.candidates(v.tolist(), ef)[:10]) & set(ref)) for v, ref in zip(q, ids)
    ]
    return {
        "rows": rows,
        "dim": dim,
        "queries": queries,
        "ef": ef,
        "hits": hits,
        "recall": sum(hits) / (10 * queries),
        "elapsed_s": time.monotonic() - start,
        "platform": platform.platform(),
        "native": native.__version__,
        "numpy": np.__version__,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1000000)
    parser.add_argument("--dim", type=int, default=16)
    parser.add_argument("--queries", type=int, default=100)
    parser.add_argument("--ef", type=int, default=512)
    args = parser.parse_args()
    if min(args.rows, args.ef) < 10 or min(args.dim, args.queries) < 1:
        parser.error("require at least 10 rows, ef >= 10 and positive dimensions and queries")
    result = run(**vars(args))
    print(json.dumps(result))
    if result["recall"] < 0.95:
        raise SystemExit(3)
