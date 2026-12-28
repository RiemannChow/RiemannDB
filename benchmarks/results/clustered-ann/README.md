# Clustered ANN throughput

Release native wheel, macOS x86_64, CPython 3.12.2, one serial client,
OPENBLAS_NUM_THREADS=OMP_NUM_THREADS=MKL_NUM_THREADS=1. The benchmark builds a
file database of 10,000 normalized 128-dimensional vectors and a persisted
graph. It measures warm top-10 IDs after 10 warmups. Each call includes list
conversion, SQLite change detection, retrieval, ranking and ID conversion.
QPS is the reciprocal of mean query time. Recall uses brute-force cosine truth.
Both targets must hold for the same workload and parameter setting.

| Run | Queries | ef=32 QPS | ef=128 QPS | ef=128 P95 ms | Recall@10, both |
| --- | ---: | ---: | ---: | ---: | ---: |
| fast1 | 200 | 11,965 | 12,154 | 0.098 | 100% |
| fast2 | 200 | 11,895 | 11,427 | 0.124 | 100% |
| fast3 | 200 | 10,858 | 10,997 | 0.133 | 100% |
| seed137 | 1,000 | 11,706 | 10,728 | 0.147 | 100% |
| seed2026 | 1,000 | 11,704 | 11,563 | 0.123 | 100% |
| seed9001 | 1,000 | 11,894 | 11,598 | 0.119 | 100% |

Run `python -m benchmarks.file_vectors` in three fresh processes for fast1–3
(seed 42). For the other rows, add `--queries 1000 --seed N` using the seed in
the filename. Each seed changes both corpus and queries. All runs use the same
32-cluster synthetic distribution and fixed observation clock. The three
default runs repeat the same queries. The [previous report](../ann-ids/)
recorded 4,905 QPS at ef=128 with 100% recall.

## Scope and cost

The optional inverted file is built when an unfiltered approximate search
populates the bounded scan cache. The warmup absorbs training and a second
assignment check. The index stores up to 64 centroids, row lists and a row
offset table. Vectors are permuted in place. There is no additional on-disk
index. Exact scans use the offsets to retrieve original vectors.

For 2,048–16,384 eligible rows with 64–512 dimensions and identical base
strength and touch time, a confident query can scan one entire cell (up to
1,024 rows) and rerank close candidates in double precision. The cell must
contain at least ef rows. Here ef controls eligibility and fallback HNSW
breadth, not the number of rows scanned in the cell. Mixed weights,
ambiguous assignments, uncertain probes and post-index inserts fall back to
existing retrieval paths. The routing thresholds are empirical. A different
distribution can lose recall even on a confident probe.

These observations do not establish sustained throughput, cold performance
or recall on production data. The full-object median was 2,037 QPS on the
default runs. Raw JSON includes other modes, timings and per-query hit counts.
