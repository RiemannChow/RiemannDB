# Warm ANN ID throughput

Run `python3 -m benchmarks.file_vectors` in three independent processes with the
release native wheel and OPENBLAS_NUM_THREADS, OMP_NUM_THREADS and MKL_NUM_THREADS
set to 1. Host was macOS x86_64, Python 3.12.2. The unchanged harness uses a
file-backed database, 10,000 clustered 128-dimensional vectors, seed 42,
10 warmups and 200 serial top-10 queries. QPS is the reciprocal of mean timed
query latency, including list conversion and ID mapping. Recall uses exact
cosine neighbors. Each column below is a median across three runs.

| search_ids | QPS | P95 ms | Recall@10 |
| --- | ---: | ---: | ---: |
| [Previous results](../performance/), ef=32 | 3,422 | 0.428 | 98.95% |
| Warm ANN, ef=32 | 7,929 | 0.141 | 98.95% |
| Warm ANN, ef=128 | 4,905 | 0.238 | 100% |

The three ef=32 runs delivered 7,929, 7,607 and 8,064 QPS. These short runs
measure warm throughput only. The earlier USearch figure of 6,247 QPS was
index-only at ef=128 with 99.95% recall. The ef=32 result trades recall for
throughput and does not establish a speed advantage at equal recall.

The fast path requires an eligible bounded scan, a built graph and unfiltered
list or tuple input. It checks connection changes, SQLite data version and
expiry before using immutable data. Writes, cold starts and larger spaces can
take the regular path. The JSON files include the other workloads and raw
samples. The final clock reuse on cache misses and a Rust unit test were
added after these measurements.
