# Vector search benchmarks

**English** · [简体中文](README.zh-CN.md)

From the checkout, use CPython 3.10+ and Rust 1.88+ to build the optional extension. The benchmark runs locally with synthetic data.

```bash
python -m pip install . ./native
python -m benchmarks.vector_search --dataset clustered --ef 512
python -m benchmarks.vector_search --dataset uniform --ef 512
```

## v0.3.0 sample run

Each row reports milliseconds per search, measured on an x86_64 Mac with CPython 3.13.7 and SQLite 3.54.1. The last two columns apply to HNSW. Each latency cell shows median / P95.

| Dataset | Python exact | Rust exact | Rust HNSW | Build time | Recall@10 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Clustered](results/clustered.json) | 896.46 / 929.02 | 83.63 / 91.78 | 7.44 / 8.35 | 4.32 s | 100% |
| [Uniform](results/uniform.json) | 876.61 / 895.68 | 74.90 / 76.59 | 9.42 / 10.11 | 10.47 s | 97% |

## Method

- For each dataset, generate 10,000 vectors with 512 dimensions and 20 independent queries using seed 42. Clustered vectors use 32 Gaussian centers with added noise. Uniform vectors sample the unit sphere.
- Write a file-backed SQLite snapshot. Hold memory strength constant with a fixed clock and equal importance. Disable reinforcement. Warm each mode with one unmeasured call. Measure the public search call through result ID extraction, with nearest-rank P95. Exclude fixture generation and index construction.
- Verify that the ordered Top-10 IDs match across exact implementations. Average the share of exact IDs present in the HNSW result across queries. HNSW uses M=20, construction width 128 and query width 512. Reduce `--ef` to trade recall for latency.
- Use `--rows`, `--dim`, `--queries`, `--seed` and `--k` for other workloads. The fixture runs in RAM before backup. Allow additional memory for a float32 vector and graph links per indexed row.

These small synthetic runs illustrate the sensitivity to data distribution. They do not predict on-device latency, write throughput or recall with selective filters, mixed memory strengths, compressed vectors or concurrent traffic. Repeat on the target hardware with representative data before enabling approximate mode.

## Device workloads

Run from the checkout with the matching native extension. Allow several GiB of temporary disk space for the million-row workload.

```bash
python -m benchmarks.edge --rows 1000000 --dim 512 --batch 2000
python -m benchmarks.soak --cycles 500
```

- [Million-row development run](results/million.json) on x86_64 macOS. A 16 MiB cache target and full durability settings produced a 4.24 GB file after 518.9 seconds of ingestion including synthetic data generation. Median exact Top-10 latency over five calls was 6.12 ms for the most recent 1,000 rows and 11.21 s for all rows. This run used the v0.4 development SDK with the unchanged v0.3 Rust exact scorer before the native version bump. It measured neither HNSW nor recall. Use time or space filters when feasible.
- [Restart workload](results/soak.json) with 500 reopen cycles, 32,000 synthetic observations, repeated event IDs, concurrent reads and integrity checks. The simulated clock advances by 15 seconds per cycle. Wall time was about 185 seconds. The test checks behavior across aging and restarts and does not establish long-term hardware reliability.

## 1.0 acceptance and upgrade matrix

Run in a full checkout with the SDK, the native wheel, setuptools, wheel and the optional encryption dependency installed. Use a disposable target directory on the filesystem you intend to measure.

```bash
python -m benchmarks.compatibility --encrypted
python -m benchmarks.soak --cycles 100
riemanndb-acceptance --directory . --cycles 100 --backend rust
```

- The [upgrade matrix](results/compatibility-v1.json) uses Git archives pinned to the previous nine releases. It builds isolated Python wheels without a network fetch. Each historical wheel writes a file in a separate process. The current SDK upgrades a copy, verifies the original bytes and checks restored observations, indexes, event keys, claims and peer state as available. Omit `--encrypted` to run just the nine plaintext cases.
- The restart test waits for a completed background maintenance pass at least once per 20 cycles. Time advances synthetically. The test suite separately injects abrupt process exits before and after commits and forces a database page limit.
- The installed acceptance command measures p95 with one sample per cycle, using the nearest rank. A write is a single 16-row commit. A query intersects text, a two-dimensional embedding, a point and a time window. Backup, sync and verification time only contribute to total elapsed time. Choose `--max-write-ms` and `--max-search-ms` from application requirements. A zero exit without thresholds establishes functional correctness only for this workload.

Run the same checks on the target board. Include real sensors, sustained load, power interruption and recovery before approving a deployment.
