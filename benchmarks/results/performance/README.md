# File-backed performance results

Local macOS x86_64, CPython 3.12.2, SQLite 3.45.3, NumPy 1.26.4 and release
Rust extension. Compare the prior fed3956 workload with this series. Different
runs can experience different CPU and storage contention. These are observations,
not guarantees or isolated attribution to individual commits.

Run `python -m benchmarks.file_vectors` in a fresh process three times and
`python -m benchmarks.file_vectors --cold` once. The numbered captures and cold
capture come from the original comparison harness with the same data, operations,
ordering and seed. The standalone script also completed an independent smoke run.
The files include 200 timings in ms per mode after ten warmups. The p array holds
P50, P95 and P99. Load, index and reopen times are in seconds. Reopen includes
opening a new connection, verified graph restoration and the first ID query.
This is a warm OS cache test. The 10% episode filter uses group-specific truth.

| 10k by 128, median of three | Before | After | Goal |
|---|---:|---:|---:|
| Filtered ID P95 ms | 8.319 | 0.439 | <2 |
| Exact ID P95 ms | 39.662 | 2.521 | <5 |
| ID QPS, ef 32 | 1832 | 3422 | >3000 |
| Full P95 ms, ef 32 | 1.028 | 1.028 | <0.8 |
| Load 20 batches of 500, s | 4.722 | 2.788 | <1 |
| Build and persist, s | 2.483 | 0.827 | <1.5 |
| Reopen through first ID query, ms | 65.4 | 56.48 | <20 |
| Database MiB | 9.24 | 9.15 | <7 |

Recall at ef 32 changed from 99.15% to 99.00%. ID throughput ranged from
2881 to 4025 QPS. Full P95 ranged from 0.675 to 1.124 ms. Repeated searches
benefit from the scan buffer. Warmups exclude its initial population. Process
peak RSS rose from about 96 to 112 MiB, including reference data and workloads.
The opt-in immediate-cold run used 4.8125 MiB with 97.55% ID recall at ef 32,
relative to original float vectors. It trades accuracy for storage.

## Scaling and concurrency

Run `python -m benchmarks.million_database`. Both million-row captures used
file databases and complete memory queries. They were collected during development
before subsequent ingestion and small-space caching changes. The million-row
space exceeds the cache limit. The first graph reached 93.4% at ef 768.
The tuned graph reached 99.2% at ef 512 and 768 with P95 of 91.95 and
101.04 ms respectively. At ef 128 it reached only 83%. The extra exploration
on large graphs trades CPU time for recall. See the raw hit counts in
[million-first.json](million-first.json) and [million-tuned.json](million-tuned.json).

Run `python -m benchmarks.concurrent_vectors` for the WAL baseline.
The default rollback-journal trial encountered a database lock. The dedicated
WAL trial completed 400 reads and 800 inserted rows with a final integrity
check. Read P95 was 332.54 ms and batch write P95 was 47 ms. This small 2D
workload establishes a contention baseline only. Do not compare its wall rate
to the serial 128D tests. No durability settings were relaxed in the SDK.
