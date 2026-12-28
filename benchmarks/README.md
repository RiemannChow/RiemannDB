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

- The [upgrade matrix](results/compatibility-v1.json) uses Git archives pinned to the previous eighteen releases. It builds isolated Python wheels without a network fetch. Each historical wheel writes a file in a separate process. The current SDK upgrades a copy, verifies the original bytes and checks restored observations, indexes, event keys, claims and peer state as available. Omit `--encrypted` to run just the eighteen plaintext cases.
- The restart test waits for a completed background maintenance pass at least once per 20 cycles. Time advances synthetically. The test suite separately injects abrupt process exits before and after commits and forces a database page limit.
- The installed acceptance command measures p95 with one sample per cycle, using the nearest rank. A write is a single 16-row commit. A query intersects text, a two-dimensional embedding, a point and a time window. Backup, sync and verification time only contribute to total elapsed time. Choose `--max-write-ms` and `--max-search-ms` from application requirements. A zero exit without thresholds establishes functional correctness only for this workload.

Run the same checks on the target board. Include real sensors, sustained load, power interruption and recovery before approving a deployment.

## Device endurance

The [300-second sample](results/endurance-300s-v1.1.jsonl) completed 596 commits and wrote 4,768 synthetic observations while older records expired. This is a host smoke test.

Run the comparison from the checkout using the actual target disk. Each batch size uses a fresh file and the same 1 KiB payload size. The writer runs without pacing. The default comparison uses batches of 1, 16 and 64 observations for 30 seconds each. The [10-second sample](results/ingest-v1.1.json) was collected on an x86_64 Mac during a concurrent short run. Compare throughput and commit latency on the deployment hardware before choosing a batch size.

```bash
python -m benchmarks.ingest --directory . --seconds 30 --batches 1 16 64
riemanndb-endurance --directory . --seconds 300 --hz 2 --batch 8 --checkpoint 60
```

The endurance command runs on a disposable database with synthetic events. It checks the storage profile, writes with real elapsed time, samples read-back, verifies integrity and reopens the file. The test uses a 60-second half-life and a 300-second retry window to cycle data. It does not change the application's stored policy. Each JSON line records progress, available storage, the hottest readable Linux thermal zone in °C and the nearest-rank batch p50/p95/p99 for up to 4,096 recent commits. Use `--min-rows-s` and `--max-p99-ms` to set local thresholds. Exit 3 signals an unmet target or a write gap over 120 seconds. Exit 1 signals a failed run. A missing final record is incomplete.

Run the following on each board, selecting `jetson` or `raspberry-pi`. Use a new results directory and keep the board powered. Each duration is a separate continuous run. `--require-board` checks both the Linux device tree and ARM64. A generic ARM64 runner cannot pass this gate.

```bash
board=jetson
mkdir -p results
for duration in 24h 72h 7d
do
  riemanndb-endurance --directory . --profile "$board" --require-board \
    --duration "$duration" --checkpoint 60 > "results/$board-$duration.jsonl" || exit 1
done
```

Collect the six logs in a single directory and run `python -m benchmarks.board_reports results`. It checks the SDK version, device match, target duration, increasing row counts, heartbeat gaps and final verdict. Reports are operator-supplied evidence. CI runs a short workload and simulates a torn page with a recoverable rollback journal. Target sensor input and physical power loss need separate hardware trials.

### Device evidence

Run one endurance log per board and duration with a fresh directory for each release. Use the vendor's monotonic wear indicator in its own units. Have the vendor collector refresh a single integer file atomically at least once per checkpoint. Set the limit for that medium and workload. Add `--wear-counter /path/to/counter --max-wear-delta N` to each run and verify all six logs with `python -m benchmarks.board_reports reports --require-wear`. A missing, decreasing or excessive sample fails the gate. Host writes and file size do not measure physical wear.

For an independent restart check, use a new disposable database on an isolated board. Record the JSON lines from `riemanndb-durability write trial.db --board raspberry-pi` on a separate host. After the lab's power test, copy only the last complete receipt to last.json. Run `riemanndb-durability verify trial.db --board raspberry-pi --receipt last.json` on the same board. Keep the controller log and the receipt alongside the result. A changed boot ID cannot establish the cause of a restart.

## Vector latency and board validation

Install the SDK and native extension from the same checkout. NumPy is required
only for these two vector experiments. Use Python 3.12 and NumPy 1.26.4 to
reproduce the workload. Both scripts emit JSON and exit 3 on a missed target.

```sh
python -m pip install . ./native numpy==1.26.4
python -m benchmarks.latency_gate
python -m benchmarks.million_ann --rows 1000000 --dim 16 --queries 100 --ef 512
```

For a built index, use `db.search(vector=q, approximate=True, ef_search=32,
reinforce=False)` for full results or `db.search_ids(vector=q, approximate=True)`
for ranked integer IDs without reinforcement. The latter accepts the same
filters as search except reinforce. It defaults to exact search and uses ef=32
when approximate. Full search retains ef=512 for compatibility. Set ef at least
as high as limit or the query falls back to scanning. Select a larger ef when
quality matters. SQL filters, history, newer observations and expiry still apply.

The latency gate measures 10k clustered 128D unit vectors, ten warmups and 200
serial in-memory Top-10 queries. At ef=32 it requires full-result P95 under
1 ms, ID throughput over 2k/s and both recalls at least 95%. Measure on the
target machine. The separate million-row test isolates the native graph on
uniform unit vectors, with streaming exact cosine ground truth and a 95%
Recall@10 threshold. It excludes SQLite, decay and application-level filters.
Do not extrapolate these two experiments to a million 128D database records.

On a physical Jetson with tegrastats on PATH, use a new output directory:

```sh
python -m benchmarks.jetson_power ./jetson-24h --seconds 86400 > jetson-summary.json
```

Keep power.log and endurance.jsonl together with the summary. System RAM and
input-rail power include other workloads. Sampling is nominally once a second.
The command requires VDD_IN or POM_5V_IN and at least 90% sample coverage.
It does not establish storage wear or power-cut durability.

### Performance series

Build the Python package and its matching Rust extension from this checkout.
Use a dedicated directory on the target storage device for measurements.

- Run `python -m benchmarks.million_database` for 1,000,000 file-backed
  memories, 128 dimensions and 100 complete Top-10 queries per setting.
  The deterministic 32-cluster fixture uses a fixed clock, no reinforcement
  and a streaming exhaustive NumPy reference. Budget several GiB of RAM and
  scratch space. Exit 3 means the ef=768 result missed 95% recall.
- Run `python -m benchmarks.concurrent_vectors --readers 4 --operations 100`
  for a temporary WAL database with independent connections. Each reader
  performs exact searches on two-dimensional data. One writer commits eight
  rows per operation. The run checks the final count and integrity. Wall time
  includes the slowest worker. WAL is local to this experiment.
- The plain caption/vector batch path groups FTS and checksum writes. A
  persisted Policy with cold_after_s=0 opts into lossy int8 storage. Default
  vectors remain float32. Re-evaluate recall before using this option.
- Repeated read-only ranking on stable, small spaces can allocate a native
  scan buffer (up to 8 MiB for vector data and ranking fields per connection,
  plus temporary Python objects). Explicit index limits disable this path.
  The buffer is rebuilt after writes or expiry. Broad or complex filters
  retain SQL evaluation. A bounded episode filter may use exact scoring
  instead of ANN. Benchmark warm and cold queries separately.

## Publish a bilingual performance update

The Pages workflow renders both editions on every main push. PRs only build and
test. The workflow publishes reviewed captures and never times the shared runner.

For a comparable 10k warm ID report, use the documented Mac environment and the
release wheel for the measured commit. Save three independent default runs of
`python -m benchmarks.file_vectors` as separate JSON files under a new
`benchmarks/results/<directory>/`. Include a README with hardware and methodology.
Append a record to `benchmarks/pages.json` with the measured commit, directory and
three file stems. Optional validation seeds use `seed<N>.json` from
`python -m benchmarks.file_vectors --queries 1000 --seed N`. Keep different
hardware or workloads separate. Update both methodology paragraphs if needed.

Run `python -m benchmarks.render_pages` and commit the captures, manifest and
rendered docs together. The last record supplies the headline. The workflow
checks the summaries against raw timings and hit counts before deployment.
