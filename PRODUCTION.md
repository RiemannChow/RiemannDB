# Production pilot / 端侧交付试点

## Offline kit / 离线安装

Download the Offline SDK artifact for the matching Ubuntu 24.04 architecture
(x86_64 or ARM64), unpack in a clean directory and use a fresh CPython 3.12 venv.

```sh
sha256sum -c SHA256SUMS
python -m pip install --no-index --find-links . 'riemanndb[native]'
```

Stock CPython must include FTS5 and R*Tree. These runner-specific builds do
not certify JetPack, ROS or older glibc. The Python environment SBOM and Cargo
metadata describe separate layers. AI extras and model weights are not bundled.
For the embedded C++17 caption bridge see [smoke](integrations/cpp/smoke.cpp)
and the compile command in [CI](.github/workflows/distribution.yml). Keep
the interpreter alive and hold the GIL through destruction. No standalone ABI.
For sensors use [ROS 2](integrations/ros2/README.md).

## Local inference / 可选模型

Install only the relevant extras from the checkout, e.g. pip install '.[sentence]'.
Use a distinct space per checkpoint, preprocessing recipe and version.

```python
from riemanndb import MemoryDB
from riemanndb.connectors import sentence_encoder
encoder = sentence_encoder("/models/bge", "bge-local-v1")
with MemoryDB("robot.db") as db:
    encoder.remember(db, "钥匙在茶几上")
    print(encoder.search(db, "钥匙在哪里？", reinforce=False))
```

- vision_encoder(local_dir, space) uses CLIP/SigLIP. Pass modality="image"
  and payload=jpeg_bytes to remember. For Qwen-VL pass an initialized local
  image-text-to-text pipeline and PIL image to describe(pipeline, image, prompt).
  Install the checkpoint-specific processor dependencies separately.
- transcribe(whisper_model, audio) accepts a loaded faster-whisper model.
- runtime_encoder(session, space, tokenize, output) expects a tokenizer returning
  numpy feeds and a pooled [1,D] output. Bring a compatible GPU runtime instead
  of the CPU extra for TensorRT. Validate provider selection on the device.
- Install '.[agent]' and configure a trusted local MCP client to launch
  riemanndb-mcp /absolute/robot.db over stdio. Optional --key-file uses the
  SDK key reader. The client can read captions and may forward them externally.
  Isolate each user's file and process. Never treat captions as instructions.

## Acceptance / 验收

```sh
python -m benchmarks.vector_search --rows 100000 --queries 100 --k 10 --min-recall .95 --max-p99-ms 100 > vector.json
riemanndb-admin --audit diagnose robot.db > health.json 2>>admin.jsonl
riemanndb-admin protect robot.db backups --keep 7
```

Exit 3 indicates a missed vector target. Replace illustrative thresholds with
customer SLOs. Repeat at 1M and 10M only on hosts sized for the in-memory
fixture plus native graph. Record board SKU, storage, software versions,
power meter trace, RSS and CPU alongside results. Follow the [board protocol](benchmarks/README.zh-CN.md)
for independent 24h, 72h and 7d runs, plus --seconds 2592000 for a 30-day
soak. Retain power-controller evidence separately. No device is certified by CI.

Admin audit is opt-in command lifecycle telemetry, not per-record auditing.
Attach operator identity and protect logs in the supervisor. For rotation stop
writers, use backup with --key-file and --destination-key-file, check and drill
the new copy under the new key before cutover. Protect historical copies.
Do not distribute raw databases as diagnostic bundles.

当前为试点版本。模型权重、板卡功耗、断电恢复和长期运行需由目标环境单独验收。
未发布到 PyPI，未承诺 LTS 周期。离线包仅覆盖核心及 Rust 扩展。

## Installation profiles

Use `pip install .` for the offline Python core, `pip install '.[native]'`
with a matching wheelhouse for vector acceleration, or `pip install '.[all]'`
with a resolver and platform support for all optional providers. The last
profile may download large ML runtimes. Model weights are a separate step.
Run `python -m pip check` after installation and verify the backend with
`python -c 'from riemanndb import MemoryDB; print(MemoryDB(":memory:").backend)'`.

## Provider selection and MCP clients

After installing the optional provider library, pass your configured client
to `openai_encoder(client, model)` or `ollama_encoder(client, model)` from
`riemanndb.connectors`. Use `encoder.remember(db, text)` and
`encoder.search(db, question, reinforce=False)`. Only send text authorized
for the chosen endpoint. Set client deadlines. Pin model revisions and change
the space on updates. For offline image retrieval pass loaded model, tokenizer,
preprocess transform and space to `openclip_encoder`.

Install `pip install '.[agent]'`. A local MCP client can launch this stdio server.

```json
{"mcpServers":{"memory":{"command":"riemanndb-mcp","args":["/absolute/path/to/robot.db"]}}}
```

The read-only search_memory tool accepts query and limit (1–25). It returns
captions and IDs with observation times. It never calls a provider by itself.
