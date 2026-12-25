# 向量检索基准测试

[English](README.md) · **简体中文**

在仓库根目录使用 CPython 3.10+ 和 Rust 1.88+ 构建可选扩展。测试数据在本地生成，运行时无需联网。

```bash
python -m pip install . ./native
python -m benchmarks.vector_search --dataset clustered --ef 512
python -m benchmarks.vector_search --dataset uniform --ef 512
```

## v0.3.0 实测样例

测试环境为 x86_64 Mac、CPython 3.13.7 和 SQLite 3.54.1。延迟以毫秒为单位，依次列出中位数和 P95。建图耗时与召回率均针对 HNSW。

| 数据集 | Python 精确 | Rust 精确 | Rust HNSW | 建图耗时 | Recall@10 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [聚类](results/clustered.json) | 896.46 / 929.02 | 83.63 / 91.78 | 7.44 / 8.35 | 4.32 秒 | 100% |
| [球面均匀分布](results/uniform.json) | 876.61 / 895.68 | 74.90 / 76.59 | 9.42 / 10.11 | 10.47 秒 | 97% |

## 测试方法

- 每组用随机种子 42 生成 1 万条 512 维向量和 20 个独立查询。聚类组在 32 个高斯中心周围叠加噪声，均匀组在单位球面采样。
- 对同一个 SQLite 文件快照执行检索。使用固定时钟、相同的重要性和记忆强度，关闭命中强化。每种模式先预热一次。计时从调用检索接口开始，到提取结果 ID 结束，按最近秩法计算 P95。数据生成和建图不计入检索耗时。
- 校验两种精确检索返回的前 10 个 ID 及顺序一致。逐次计算 HNSW 命中精确结果的比例，再取平均值。HNSW 参数为 M=20、建图宽度 128、查询宽度 512。调小 `--ef` 可以观察延迟和召回率之间的取舍。
- 使用 `--rows`、`--dim`、`--queries`、`--seed` 和 `--k` 修改负载。测试数据在内存中生成后再备份到磁盘。每条索引记录还需要一份 float32 向量和图连接的内存空间。

这两次小规模合成测试展示了数据分布对结果的影响。实际设备的延迟、写入吞吐量，以及严格过滤、记忆强度差异、量化和并发下的召回率仍需单独测量。开启近似模式前，请在目标硬件上使用真实数据复测。

## 设备负载测试

在仓库根目录安装匹配的原生扩展后运行。百万条测试需预留数 GiB 临时空间。

```bash
python -m benchmarks.edge --rows 1000000 --dim 512 --batch 2000
python -m benchmarks.soak --cycles 500
```

- [百万条开发期测试](results/million.json) 在 x86_64 Mac 上运行。缓存目标 16 MiB，使用默认持久化设置，包含生成合成数据的写入耗时 518.9 秒，主文件约 4.24 GB。各查询 5 次，精确检索前 10 条的中位耗时在最近 1,000 条内为 6.12 毫秒，全量扫描为 11.21 秒。该次长测在原生模块升版前启动，使用 v0.4 开发版 SDK 和未改动的 v0.3 Rust 精确打分器。未测百万条 HNSW 或召回率。建议优先限定时间或空间范围。
- [重开测试](results/soak.json) 共 500 轮，包含 32,000 条合成观测、事件重试、并发查询和完整性检查。每轮推进模拟时钟 15 秒，实际运行约 185 秒。测试覆盖老化与重开逻辑，设备上的长期可靠性仍需实测。

## 1.0 验收与升级矩阵

使用保留完整 Git 历史的工作区，预先安装 SDK、原生扩展、setuptools、wheel 和可选加密依赖。在要测试的文件系统中选择临时工作目录。

```bash
python -m benchmarks.compatibility --encrypted
python -m benchmarks.soak --cycles 100
riemanndb-acceptance --directory . --cycles 100 --backend rust
```

- [升级矩阵](results/compatibility-v1.json) 从固定的十八个历史提交离线构建 Python wheel，分别在独立进程中写入旧库。当前 SDK 升级副本，逐字节核对源文件，并按各版本的能力验证观测、索引、事件去重、证据和同步状态。去掉 `--encrypted` 可单独运行十八种明文场景。
- 重开测试每 20 轮至少等待一次后台维护完成，采用模拟时钟。测试套件还会在提交前后强制退出进程，并模拟数据库页数耗尽。
- 安装后的验收命令每轮各采样一次，按最近秩计算 P95。一次写入提交 16 条记录，一次查询组合文本、二维向量、空间坐标和时间窗口。备份、同步和校验仅计入总耗时。根据应用要求设置 `--max-write-ms` 和 `--max-search-ms`。未指定阈值时，成功退出只代表本次功能检查通过。

量产前请在目标板上复测，包含真实传感器、持续负载、断电和恢复。

## 板端耐久测试

[300 秒样例](results/endurance-300s-v1.1.jsonl) 共提交 596 批、写入 4,768 条合成数据，期间有记录到期。该样例仅用于主机短测。

在仓库根目录用目标磁盘执行。每组使用新文件、1 KiB 附件和不限速写入，默认分别用每批 1、16、64 条记录持续写入 30 秒。[10 秒样例](results/ingest-v1.1.json) 来自一台同时在跑短测的 x86_64 Mac。选择批量大小时，请对比实际设备的吞吐量和提交延迟。

```bash
python -m benchmarks.ingest --directory . --seconds 30 --batches 1 16 64
riemanndb-endurance --directory . --seconds 300 --hz 2 --batch 8 --checkpoint 60
```

耐久测试在临时数据库中写入合成事件，按实际经过的时间运行，检查存储配置、读回内容、数据完整性和重启恢复。测试使用 60 秒半衰期和 300 秒重试窗口来加速数据轮换，不会修改业务库策略。每行 JSON 记录写入进度、可用磁盘空间、可读取的 Linux 温区最高温度（摄氏度），以及最近最多 4,096 批提交延迟的 P50、P95 和 P99。可用 `--min-rows-s` 和 `--max-p99-ms` 设置目标。未达标或写入间隔超过 120 秒时返回 3，运行失败返回 1。缺少完成记录的日志不算通过。

分别在两块板上执行下列代码，把板型设为 `jetson` 或 `raspberry-pi`。使用新结果目录并保持供电，每个时长都是一次独立的连续测试。`--require-board` 同时核对 Linux 设备树和 ARM64 架构，普通 ARM64 节点无法通过实机检查。

```bash
board=jetson
mkdir -p results
for duration in 24h 72h 7d
do
  riemanndb-endurance --directory . --profile "$board" --require-board \
    --duration "$duration" --checkpoint 60 > "results/$board-$duration.jsonl" || exit 1
done
```

将六份日志收集到同一目录，运行 `python -m benchmarks.board_reports results`。检查器核对 SDK 版本、板型、目标时长、行数增长、心跳间隔和最终结果，日志由测试人员提供。CI 运行短测，并模拟存在回滚日志时数据页写到一半的恢复过程。真实传感器输入和物理断电仍需专门的硬件试验。

### 实机验收材料

每版使用新的报告目录，各板型和时长分别生成日志。使用设备厂商提供的单调磨损指标，保留原始单位。厂商采集器至少每个检查周期原子更新一次整数文件，按介质和负载制定上限。各轮添加 `--wear-counter /path/to/counter --max-wear-delta N`，再用 `python -m benchmarks.board_reports reports --require-wear` 校验全部六份日志。缺采、回退或超限都不能通过。主机写入量和文件大小无法直接证明物理磨损。

在隔离测试板上使用新的临时数据库。由另一台主机保存 `riemanndb-durability write trial.db --board raspberry-pi` 输出的 JSON 行。实验室完成断电测试后，把最后一条完整回执单独保存到 last.json，在同一块板上执行 `riemanndb-durability verify trial.db --board raspberry-pi --receipt last.json`。归档电源控制器日志、回执和校验结果。启动 ID 变化无法证明重启原因。

## 检索性能与 Jetson 验收

[运行步骤与参数](README.md#vector-latency-and-board-validation)。建图后使用
`db.search_ids(vector=q, approximate=True)` 获取有序 ID，不强化记忆，不加载正文。
完整结果可显式传入 `ef_search=32`，原接口默认值保持 512。
万条 128 维聚类向量用于测端到端延迟，百万条 16 维随机单位向量仅测原生图召回。
Jetson 采集需要真机和 tegrastats，输出整机内存、输入功率及持续写入日志。

本机 macOS x86_64 实测，Python 3.12.2、NumPy 1.26.4、Rust release。

- [万条 128 维结果](results/latency-10k.json)中，ef=32 时完整检索 P95 为 0.886 ms，ID 检索为 2263 QPS，二者 Recall@10 均为 99.15%。这是单次串行内存测试，结果随机器负载变化。
- [百万条 16 维结果](results/million-ann-16d.json)中，ef=512 时原生 HNSW 在 100 次查询中命中 1000/1000，Recall@10 为 100%。总耗时包括生成、建图、暴力真值计算和检索。该轮使用改动前的 2.0.0 原生图实现，本次提交没有修改图算法。此项独立于 SQL 和新批量重排路径。
