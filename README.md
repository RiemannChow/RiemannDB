[Open the local Studio guide](STUDIO.md)

[![RiemannDB — Local memory for robots](docs/banner.png)](https://riemannchow.github.io/RiemannDB/)

**English** · [简体中文](README.zh-CN.md)

**Local memory for robots and embodied agents.** Store camera frames, audio, text and sensor observations in a single SQLite database. Search by description, embedding, time and 3D position from Python, entirely on the device.

[Docs](https://riemannchow.github.io/RiemannDB/) · [Architecture](https://riemannchow.github.io/RiemannDB/#architecture) · [Python API](https://riemannchow.github.io/RiemannDB/#api) · [Example](examples/home_robot.py) · [Tests](tests/test_memory.py)

## Where did the robot last see the keys?

The camera reports the front door, then the coffee table. A delayed observation from the hallway arrives last. RiemannDB uses the observation time to keep the coffee table current. Ask for the history of the same fact to recover all three locations.

[Explore the replay](https://riemannchow.github.io/RiemannDB/#replay) · [Connect a camera or microphone](https://riemannchow.github.io/RiemannDB/#integration)

## Run locally

Use Python 3.10+ with SQLite built with FTS5 and R*Tree. The example uses the standard library, synthetic media and sample vectors. It runs without a server, network connection or model download.

```bash
git clone https://github.com/RiemannChow/RiemannDB.git
cd RiemannDB
python3 -m examples.home_robot
python3 -m unittest discover -v
```

For Chinese output, run `python3 -m examples.home_robot --lang zh`. To use the SDK in another project, activate its virtual environment and run `python -m pip install .` from the checkout. For offline devices, build with `python -m pip wheel --no-deps . -w dist`, copy the wheel, then run `python -m pip install --no-index riemanndb-2.0.0-py3-none-any.whl` on the device.

```python
from riemanndb import MemoryDB

with MemoryDB("robot.db") as db:
    db.remember("Keys by the front door", fact="keys.location", observed_at=100)
    db.remember("Keys on the coffee table", fact="keys.location", observed_at=120,
                position=(2, 1, 0.6), vector=[1, 0.2, 0], space="demo")
    hits = db.search("keys", since=110, until=130, near=(2, 1, 0.5),
                     radius=0.5, vector=[1, 0, 0], space="demo")
    print(hits[0].text)  # Keys on the coffee table
```

Replace the example times with Unix seconds and supply coordinates in a shared frame. Your application generates captions and embeddings. Use a separate `space` for each model and version.

## v2.0 Episodic and semantic memory

Attach an `episode` and application labels `subject`, `property`, `value` in metadata. Use `replay_episode()` for event-time history and `associated()` for nearby observations from other modalities. Rerun `consolidate()` after new labels arrive. The latest vote per source must agree, with two sources by default. Disagreement withdraws the previous summary. Use `recall()` for the supported answer and `trace()` for provenance. `manage_episode()` accepts pin, release, archive or purge. Purge cascades across episode boundaries through evidence.

[Run the keys example](examples/episode.py) · [Explore consolidation and withdrawal](https://riemannchow.github.io/RiemannDB/#release-2-0)

2.0 keeps file format 7 and the public v1 signatures. Upgrade receivers before enabling withdrawal collection. Board qualification requires independent device reports.

## v1.2 Storage governance

Register every receiver with `sender.acknowledge(receiver.replica_id, 0)` before collection. Only advance from its committed `receiver.sync_cursor(sender.replica_id)`. Call `govern_storage()` periodically. It doubles the batch below 20% headroom, expires retry guards and reclaims confirmed withdrawals while retaining fact cutoffs. `retire_receiver(id)` permanently excludes a device. Reseed stale receivers from zero in a new database. Upgrade all peers first. Pass a previous `storage_forecast()` sample to estimate seconds left at the observed page growth rate. Allow extra disk for journals.

## v1.3 Sensor ingestion

Recorder coalesces writes for 2–20 ms and prioritizes odometry, images and IMU in that order within each queue window. Set ROS 2 `submit_timeout_s` for bounded waiting. Zero returns immediately on a full queue. Track per-sensor drops and batch sizes in `stats()`. After building a Rust index, call `extend_vector_index(batch=128)` to append new vectors in memory. Search also scores the unindexed tail. Rebuild to save a fresh snapshot.

## v1.4 Recoverable transfer

Exchange `feed_state()` over a trusted channel. Check `receiver.sync_plan(state)` for rollback or a changed generation before pulling. For large transfers, drain `sender.stream_chunks(...)` into a dedicated `FrameStore` with `append()`. Resume the same transfer using `incoming.append(outgoing.frames(incoming.offset))` in bounded ranges. Pass `incoming.frames()` to `apply_chunks`. Reuse the original frames. Set a transfer encryption key to keep persisted frames encrypted and remove spools after confirmation. Drivers without blobopen may buffer a payload during the final write.

## v1.5 Operations

Run one `riemanndb-admin protect robot.db vault --cycles 0 --interval 86400 --keep 7` worker under supervision. It restores and verifies each backup before rotation. Check `diagnose robot.db --min-free-bytes 104857600` for JSON alerts and exit 3. Run `drill backup.db scratch` in an existing directory. With all writers stopped, `rollout robot.db slot` creates a new directory and verified copy. Test through `slot/current.db` read-only. Before writes, `rollback slot` switches the link back for the previous binary. Divergence requires reconciliation. Use a private directory with symlink support.

## v1.6 Board acceptance

For Jetson and Raspberry Pi run `riemanndb-endurance` with `--require-board --duration 7d` and a vendor-supplied monotonic integer file via `--wear-counter` and `--max-wear-delta`. Repeat for 24h and 72h. `--production-retention` uses the real profile instead of short test windows. On a dedicated lab device run `riemanndb-durability write trial.db --board jetson`. Save the last complete JSON receipt off-board. After a separate lab power test run `riemanndb-durability verify trial.db --board jetson --receipt last.json`. A changed boot ID confirms a restart only. Preserve independent power-controller evidence.

## Production checks in 1.1

Upgrade receivers to 1.1.1 before senders to support fact withdrawal markers. Sync export verifies stored metadata and vector checksums. On restore, [reconcile the old sender](https://riemannchow.github.io/RiemannDB/#sync) before re-pairing.

Use `db.set_storage_budget(512 << 20, reserve_bytes=16 << 20)` to cap the main file across 1.1 writers. Inspect page usage with `riemanndb-admin storage robot.db`. Deep checks verify metadata, vector normalization, stored content digests and sync structures.

For large attachments, use [chunked sync](https://riemannchow.github.io/RiemannDB/#transfer). Install `python -m pip install '.[transport]'` to enable optional encryption. Both peers need 1.1 for the new transfer API. The original packet API remains available.

Run `python -m benchmarks.ingest --directory . --seconds 30` for a batch comparison. See [device endurance tests](benchmarks/README.md#device-endurance) for real-time 24-hour, 72-hour and seven-day runs. CI exercises short runs, disconnected replicas and simulated crash recovery.

## 1.0 upgrade and acceptance

**Patch 1.0.1**

Upgrade both peers to 1.0.1. Changes apply in publication order, including equal-time replacements. An expired replacement invalidates the previous vote from the same source. When a local copy expires or is evicted, surviving claims retain the peer and record IDs needed for a later withdrawal. Review older replicas against a trusted source if 1.0.0 already discarded the mapping or acknowledged a missed update. Upgrading cannot reconstruct that history.

The first writable open adds withdrawal tracking to format 7. The ROS 2 recorder only attaches committed poses. If a pose is rejected and no valid earlier pose exists, the frame remains unlocated. Deep checks, backup, restore and upgrade reject zero-length or non-finite embedding norms, including all-zero quantized vectors.

Version 2.0 preserves the v1 Python calling conventions, defaults and result fields. Stop writers, upgrade to a verified copy and check application queries before switching paths. Keep the original for rollback before cutover. Later writes do not flow back to the old file. [Upgrade guide](https://riemannchow.github.io/RiemannDB/#acceptance)

```bash
riemanndb-admin upgrade robot.db candidate.db
riemanndb-admin check candidate.db
riemanndb-acceptance --directory . --cycles 100
```

## How it works

| Capability | Core behavior in v2.0 |
| --- | --- |
| Multimodal retrieval | Each description can carry a binary payload, JSON metadata and a vector. Link observations with `episode`. FTS5 matches phrases, including Chinese characters. Cosine search stays within one embedding space. |
| Retention | Importance, confidence, hit count and elapsed time determine strength. Search reinforces hits by default. Set `reinforce=False` for inspection. Expired records disappear from queries before cleanup. |
| Space and time | An R*Tree box filter and exact 3D distance check intersect with the coordinate frame, inclusive time interval and other predicates. |
| Conflicts | A single winner per `fact` is selected by observation time, then confidence, then ID. Use `history=True` to include retained older versions. |
| Offline operation | Use one connection per thread. Writes, index updates and evictions share a SQLite transaction. |
| Compression | Cold vectors are quantized from float32 to int8. Payloads use lossless zlib when smaller. Capacity pressure triggers compression before eviction. |

![Application, Python API, write and retrieval paths, maintenance and SQLite](docs/architecture.svg)

## Evidence and conflicting claims

Use `claim()` to record what each source believes. `recall()` weighs trust, age and supporting observations. It withholds the value when evidence is weak or contradictory. Existing `fact` writes retain their time-based rule.

```python
from riemanndb import MemoryDB

with MemoryDB(":memory:", clock=lambda: 100) as db:
    photo = db.remember("Keys on the table", source="front", modality="image")
    db.claim("keys", "location", "Table", source="vision",
             confidence=0.90, evidence=[photo], valid_for_s=60)
    db.claim("keys", "location", "Drawer", source="voice",
             confidence=0.85, event_id="utterance-7")
    db.set_source_trust("voice", 0.5)
    answer = db.recall("keys", "location", include_evidence=True)
    print(answer.status, answer.value)  # probable Table
```

[Interactive guide and scoring](https://riemannchow.github.io/RiemannDB/#evidence)

## Vector search

Exact search works with the standard library. To accelerate it, run `python -m pip install ./native` in the checkout with Rust 1.88+ and CPython 3.10+. The default `backend="auto"` uses the installed extension when available. Set `backend="python"` or `backend="rust"` to require a specific implementation.

To opt in to approximate search after ingesting vectors, call `db.build_vector_index("demo")` and then `db.search(vector=[1, 0, 0], space="demo", approximate=True)`. HNSW uses extra RAM per connection. Pass `persist=True` when building, then call `db.load_vector_index("demo")` after reopening. Rebuild if indexed vectors are deleted or quantized. New rows are scored exactly and SQLite rechecks filters and visibility. Use exact search when every match matters.

Warm unfiltered approximate searches without reinforcement can use an in-memory inverted file for well-separated clusters with uniform strength and touch time. A confident probe searches a whole cluster and reranks candidates. Other queries can fall back to HNSW. The initial scan takes additional time and memory. See the [clustered ANN benchmark](benchmarks/results/clustered-ann/) for eligibility, measurements and limitations.

[Integration guide](https://riemannchow.github.io/RiemannDB/#vector-search) · [Latency and recall benchmarks](benchmarks/README.md)

## Encryption and privacy

SQLite files are plaintext by default. Install `python -m pip install ".[encryption]"` and use `MemoryDB(path, key=key)` for SQLCipher. Use `MemoryDB.open_profile(root, profile, key=key)` with a dedicated file and a different random 32-byte key for each user. The application authenticates users and retrieves keys from device storage. Use `read_only=True` for readers.

Create an encrypted copy with `db.backup(new_path, key=new_key)`. Use `db.purge(id)` to remove dependent claims and rebuild indexes. If an intermediate claim expires or is forgotten, the surviving links still support later deletion. Upgrading cannot reconstruct links already lost. This leaves earlier backups untouched and cannot guarantee physical erasure. [Security guide](https://riemannchow.github.io/RiemannDB/#security)

## Reliability and recovery

Opening a v0.1–v0.9 database upgrades it to format 7 in a one-way transaction. Back up the closed database first. Upgrading v0.1 also reads existing media to establish checksums. SQLite handles hot-journal recovery. Use a reliable local filesystem and storage that honors flushes.

Pass `source` and `event_id` to `remember()` to make retries idempotent. The same observation returns its original ID. Different content raises `EventConflictError`. Removed events raise `EventGoneError` within the configured retry window, measured from first ingestion (30 days by default). A deleted fact stays unknown until a strictly newer observation arrives.

Call `db.check_integrity()` for deep verification or `db.health_check()` for a summary. Use `db.backup("snapshot.db")` and `MemoryDB.restore("snapshot.db", "restored.db")` with **new paths** on a filesystem supporting hard links. Both operations verify the snapshot before publishing it. Run `db.rebuild_indexes()` to repair derived text and spatial indexes. Keep a separate verified backup for primary data loss. [Recovery guide](https://riemannchow.github.io/RiemannDB/#recovery)

Restore starts a new sender ID. [Reconcile the previous feed](https://riemannchow.github.io/RiemannDB/#sync) before pairing it to avoid duplicate votes.

## Jetson, Raspberry Pi and ROS 2

Use the ROS 2 recorder for compressed camera frames, odometry and IMU readings. A bounded queue separates sensor callbacks from local writes. After installing the SDK, test the target storage directory. Strict board acceptance requires an actual ARM64 device with a matching model.

Source your ROS 2 setup.bash and install the SDK into a Python environment with rclpy. Add `-p key_file:=/run/secrets/robot.key` for encrypted recording. The default is plaintext. Review topics and file permissions before recording. [Hardware guide](https://riemannchow.github.io/RiemannDB/#hardware) · [ROS 2 package and tests](integrations/ros2/README.md)

```bash
riemanndb-device --directory . --profile auto
riemanndb-ros2 --ros-args -p database:=robot.db -p robot_id:=rover
```

## Offline device sync

Choose current local observations with publish(). Publish evidence before the claims that use it. Resume from sync_cursor() on the receiver. Replaying a packet has no effect. Your application transports the authenticated plaintext packets over a protected channel or encrypted media. [Sync example](https://riemannchow.github.io/RiemannDB/#sync)

## Monitoring and maintenance

Call db.metrics() on the working connection for cumulative latency histograms, error counts and current storage usage. db.prometheus() returns text for your collector. Metrics omit observation contents and source names. No listener starts. [Operations guide](https://riemannchow.github.io/RiemannDB/#operations)

```bash
riemanndb-admin status robot.db --database-bytes 536870912 --warn-at 0.85
riemanndb-admin metrics robot.db
riemanndb-admin backup robot.db snapshot.db
riemanndb-admin restore snapshot.db restored.db
riemanndb-admin check restored.db
```

## Device resources

Watch `retired_events` and `page_headroom_bytes`. Headroom includes reusable pages. Check filesystem space separately. At 75% page use with a configured cap, the writer can drop the secondary retry index and sweep digests in batches. The default 30-day retry window still applies. If a write reaches the limit, catch `CapacityError`, pause ingestion and run maintenance to reclaim expired entries. Increase the limit if live data and retry guards still need more room.

Use `ResourceLimits` to set a main file page cap, SQLite cache target and HNSW reservation budget per connection. Optional warm and archive stages compress media without changing its contents. Commit observations together with `remember_many()`. On a file database, call `start_maintenance(interval_s=60, batch_size=64)` to schedule work and `resource_usage()` to inspect tiers and budgets. [Resource guide](https://riemannchow.github.io/RiemannDB/#resources)

## Storage and limits

A new database defaults to `Policy(budget_bytes=64*1024*1024, half_life_s=2592000, cold_after_s=604800, forget_below=0.02)`. Settings persist across connections. Age starts at ingestion or the last reinforcement. Observation time determines ordering for conflicts and time filters. Pinned records resist automatic eviction, but can be compressed, superseded or explicitly deleted. An unsustainable write raises `CapacityError` and rolls back.

The budget counts 128 estimated bytes per record plus UTF-8 fields, vectors and media. SQLite pages, indexes, journals and temporary files require additional disk space. Run `compact()` when idle and with scratch space available. Deletion does not guarantee secure erasure. Protect database files with OS permissions and disk encryption as needed.

Exact vector search scans filtered candidates. Run writes and `maintain()` outside real-time control loops. Background maintenance is opt-in. Target a Python-capable controller or companion computer. Bare-metal MCUs are outside the current scope.

## Documentation

Edit `docs/index.html` and `docs/zh/index.html` together. Both pages share CSS and JavaScript and require no build. Run `python3 -m unittest discover -v` to check examples, anchors and assets. After committing changes to main, publish the static site with `git subtree push --prefix docs origin gh-pages`.

[Apache License 2.0](LICENSE)

[Production pilot guide](PRODUCTION.md)
