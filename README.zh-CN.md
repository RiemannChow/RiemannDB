[本地记忆工作台使用指南](STUDIO.md)

[![RiemannDB · 具身智能的本地记忆数据库](docs/zh/banner.png)](https://riemannchow.github.io/RiemannDB/zh/)

[English](README.md) · **简体中文**

**给机器人和端侧智能体的本地记忆数据库。** 将图像、音频、文本和传感器观测写进同一个 SQLite 文件，按描述、向量、时间和三维位置联合检索。许可证为 Apache-2.0。

[官方文档](https://riemannchow.github.io/RiemannDB/zh/) · [架构设计](https://riemannchow.github.io/RiemannDB/zh/#architecture) · [完整示例](examples/home_robot.py) · [测试](tests/test_memory.py)

## 机器人最后一次在哪里看到了钥匙？

摄像头先上报玄关和茶几的画面，过道的记录稍后才到。RiemannDB 根据观测时间把茶几保留为当前位置。按同一个事实键查询历史，就能还原钥匙经过的三个位置。

[查看交互回放](https://riemannchow.github.io/RiemannDB/zh/#replay) · [接入相机和语音模块](https://riemannchow.github.io/RiemannDB/zh/#integration)

## 在本机运行

需要 Python 3.10+，以及启用了 FTS5 和 R*Tree 的 SQLite。无需模型、服务进程或第三方运行时依赖。支持 Linux、macOS 等可运行 Python 的主控环境，尚未面向裸机 MCU。

```bash
git clone https://github.com/RiemannChow/RiemannDB.git
cd RiemannDB
python3 -m examples.home_robot --lang zh
python3 -m unittest discover -v
```

在其他项目使用时，在虚拟环境中执行 `python -m pip install .`。如果设备不能联网，可在开发机用 `python -m pip wheel --no-deps . -w dist` 构建 wheel，将文件复制到设备后执行 `python -m pip install --no-index riemanndb-2.0.0-py3-none-any.whl`。

```python
from riemanndb import MemoryDB

with MemoryDB("robot.db") as db:
    db.remember("钥匙在玄关", fact="keys.location", observed_at=100)
    db.remember("钥匙在客厅茶几上", fact="keys.location", observed_at=120,
                position=(2, 1, 0.6), vector=[1, 0.2, 0], space="demo")
    hits = db.search("钥匙", since=110, until=130, near=(2, 1, 0.5),
                     radius=0.5, vector=[1, 0, 0], space="demo")
    print(hits[0].text)  # 钥匙在客厅茶几上
```

示例使用模拟时间和向量。实际部署时，传入 Unix 秒、同一地图坐标系下的位置，以及本地编码器输出的向量。按模型与版本区分 `space`。RiemannDB 不生成描述或向量，也不会上传数据。

## v2.0 情景与语义记忆

写入时指定 `episode`，在元数据中提供应用生成的 `subject`、`property`、`value` 标签。`replay_episode()` 按观测时间回放，`associated()` 关联同一情景中时间相近的其他模态。新标签到达后再次调用 `consolidate()`。默认至少两个来源，每个来源的最新判断必须一致，冲突时撤回旧归纳。用 `recall()` 查询结论，`trace()` 追溯证据。`manage_episode()` 支持 pin、release、archive、purge，清除会连带删除其他情景中的依赖判断。

[运行找钥匙示例](examples/episode.py) · [查看归纳和撤回流程](https://riemannchow.github.io/RiemannDB/zh/#release-2-0)

2.0 沿用文件格式 7 和 v1 的公开调用方式。请先升级接收端，再开启撤回记录回收。实机验收需要单独的设备报告。

## v1.2 容量治理

回收前为每个接收端调用 `sender.acknowledge(receiver.replica_id, 0)`，此后仅按已提交的 `receiver.sync_cursor(sender.replica_id)` 推进。定期调用 `govern_storage()`，可用空间低于 20% 时加倍处理过期去重记录和已确认的撤回标记，保留事实时间界限。`retire_receiver(id)` 永久移除下游设备。过旧副本需从空库重新同步。请先升级所有节点。给 `storage_forecast()` 传入上次采样可按实际页面增长估算剩余秒数，日志空间另留。

## v1.3 传感器写入

录制器用 2–20 毫秒合并写入，在每个队列窗口内依次优先处理里程计、图像和 IMU。通过 ROS 2 参数 `submit_timeout_s` 设置等待上限，默认为零，满队列立即返回。`stats()` 报告各类丢弃量和批量大小。创建 Rust 索引后调用 `extend_vector_index(batch=128)` 分批追加向量，尚未追加的数据仍参与检索。持久化新版快照需要重建索引。

## v1.4 可恢复传输

通过可信通道交换 `feed_state()`，拉取前用 `receiver.sync_plan(state)` 检查回退或换代。将 `sender.stream_chunks(...)` 通过 `append()` 存入本次传输专用的 `FrameStore`。按批次执行 `incoming.append(outgoing.frames(incoming.offset))`，从原始分块续传。完整后把 `incoming.frames()` 交给 `apply_chunks`。配置传输加密密钥才能加密保存分块，确认后清理暂存文件。缺少 blobopen 的驱动最终写入时可能缓存整个附件。

## v1.5 生产运维

通过进程管理器运行单个 `riemanndb-admin protect robot.db vault --cycles 0 --interval 86400 --keep 7`，每天备份并演练恢复，成功后才轮换。`diagnose robot.db --min-free-bytes 104857600` 输出 JSON 告警，告警退出码为 3。用 `drill backup.db scratch` 在已有目录演练。所有写入端停机后用 `rollout robot.db slot` 创建新目录和校验后的副本。只读验证 `slot/current.db`。首次写入前可执行 `rollback slot` 切回旧库并启用旧程序，出现新写入需先对账。请使用支持符号链接的私有目录。

## v1.6 板端验收

Jetson 和树莓派各运行 `riemanndb-endurance`，使用 `--require-board --duration 7d`，通过 `--wear-counter` 和 `--max-wear-delta` 指定厂商工具输出的单调整数文件与增量上限。另跑 24h 和 72h。`--production-retention` 启用设备真实保留策略。独立测试板执行 `riemanndb-durability write trial.db --board jetson`，将最后一条完整 JSON 回执保存在板外。实验室完成断电试验后用 `riemanndb-durability verify trial.db --board jetson --receipt last.json` 逐条核对。启动 ID 变化只能证明重启，另需电源控制器的独立记录。

## 1.1 生产验证

请先将接收端升级到 1.1.1，再升级发送端，以支持新的事实撤回标记。导出同步数据时会校验已保存的元数据和向量摘要。恢复快照后，重新配对前请[核对旧发送端](https://riemannchow.github.io/RiemannDB/zh/#sync)。

使用 `db.set_storage_budget(512 << 20, reserve_bytes=16 << 20)` 给所有 1.1 写入端设置共享的主文件上限。使用 `riemanndb-admin storage robot.db` 查看页面占用。深度校验覆盖元数据、向量归一化、内容摘要和同步结构。

大型附件可使用[分块同步](https://riemannchow.github.io/RiemannDB/zh/#transfer)，执行 `python -m pip install '.[transport]'` 安装可选加密依赖。新传输接口要求双方升级到 1.1，原有数据包接口保持可用。

使用 `python -m benchmarks.ingest --directory . --seconds 30` 对比不同批量大小的写入性能。24 小时、72 小时和 7 天的真实计时测试见[板端耐久测试](benchmarks/README.zh-CN.md#板端耐久测试)。CI 覆盖短测、设备离线同步和模拟崩溃恢复。

## 1.0 升级与上线验收

**1.0.1 修复说明**

建议同步双方一起升级到 1.0.1。接收端按发布顺序处理同一时刻的替换和撤回。新结论到期后，同一来源的旧结论也会失效。导入记录过期或被淘汰时，仍依赖它的结论会保留撤回所需的副本 ID 和记录 ID。如果 1.0.0 已丢失对应关系或确认了未正确处理的更新，升级无法恢复这段历史，请对照可信数据源核对旧副本。

首次以可写方式打开格式 7 的文件时，数据库会补充撤回追踪表。ROS 2 录制器只关联已提交的位姿。新位姿被拒绝且没有可用的历史位姿时，图像和惯性数据保留空坐标。深度校验、备份、恢复和升级都会拒绝范数为零或非有限的向量，包括全零量化向量。

2.0 保留 v1 公开 Python API 的调用方式、参数默认值和返回对象字段。升级前停止写入，将旧库升级为经过校验的新副本，再用应用查询验证。保留原文件供切换前回退。切换后产生的新写入不会自动回传。 [升级指南](https://riemannchow.github.io/RiemannDB/zh/#acceptance)

```bash
riemanndb-admin upgrade robot.db candidate.db
riemanndb-admin check candidate.db
riemanndb-acceptance --directory . --cycles 100
```

## v2.0 的六项基础能力

| 能力 | 行为 |
| --- | --- |
| 多模态检索 | 每条记录有描述，可带一份二进制附件、JSON 元数据和向量。用 `episode` 关联同一事件。FTS5 按中文单字及其他语言词元匹配短语，同空间向量按余弦检索。 |
| 重要性与遗忘 | 重要性、置信度、命中次数和时间衰减决定记忆强度。默认检索会强化命中项，观察分析可用 `reinforce=False`。过期即不可见，写入或 `maintain()` 时清理。 |
| 时空查询 | R*Tree 包围盒初筛，三维欧氏距离精筛。与 `frame`、时间闭区间和其他条件取交集。 |
| 冲突处理 | 相同 `fact` 仅一条当前值，依次比较观测时间、置信度和写入 ID，较大者胜出。用 `history=True` 查看仍保留的旧版。 |
| 离线运行 | 单文件持久化，每个线程单独连接，写入、索引和淘汰共用 SQLite 事务。 |
| 长期压缩 | 冷数据的附件按收益做 zlib 无损压缩，向量从 float32 有损量化成 int8。预算紧张时先压缩，再淘汰历史和低强度记录。 |

![设备应用、Python API、写入和检索路径、记忆维护与 SQLite](docs/zh/architecture.svg)

## 证据链与冲突推理

当传感器意见不一致时，使用 `claim()` 记录各自的判断，`recall()` 根据来源权重、时间和证据链选择结果。分数过低或结果接近时，返回未知或冲突，位置为空。原有 `fact` 写入规则保持不变。

```python
from riemanndb import MemoryDB

with MemoryDB(":memory:", clock=lambda: 100) as db:
    photo = db.remember("茶几上的钥匙", source="front", modality="image")
    db.claim("钥匙", "位置", "茶几", source="vision",
             confidence=0.90, evidence=[photo], valid_for_s=60)
    db.claim("钥匙", "位置", "抽屉", source="voice",
             confidence=0.85, event_id="utterance-7")
    db.set_source_trust("voice", 0.5)
    answer = db.recall("钥匙", "位置", include_evidence=True)
    print(answer.status, answer.value)  # probable 茶几
```

[交互演示与算法](https://riemannchow.github.io/RiemannDB/zh/#evidence)

## 向量检索

标准库即可执行精确检索。需要加速时，在具备 Rust 1.88+ 和 CPython 3.10+ 的环境中，从仓库根目录运行 `python -m pip install ./native`。默认的 `backend="auto"` 会优先使用已安装的兼容扩展，也可指定 `backend="python"` 或 `backend="rust"`。

需要近似检索时，先写入向量，调用 `db.build_vector_index("demo")`，再执行 `db.search(vector=[1, 0, 0], space="demo", approximate=True)`。每个连接的 HNSW 索引都额外占用内存。建图时传入 `persist=True` 可保存图结构，重启后用 `db.load_vector_index("demo")` 恢复。删除或量化旧向量后需要重建。新增记录会参与精确打分，SQLite 复核过滤条件和可见性。不能接受漏召回时，请使用精确检索。

[接入指南](https://riemannchow.github.io/RiemannDB/zh/#vector-search) · [延迟和召回率基准](benchmarks/README.zh-CN.md)

## 加密与隐私删除

默认存储为明文。安装 `python -m pip install ".[encryption]"` 后可用 `MemoryDB(path, key=key)` 开启 SQLCipher。使用 `MemoryDB.open_profile(root, profile, key=key)` 为每个用户分配独立文件及密钥。应用负责身份验证并从设备密钥库提供 32 字节随机密钥。只读连接使用 `read_only=True`。

用 `db.backup(new_path, key=new_key)` 生成加密副本。`db.purge(id)` 会删除依赖该记录的判断并重建索引。即使中间判断过期或被遗忘，后续清除仍能找到下游记录。升级无法重建此前已丢失的关联，也无法清理历史备份或保证物理擦除。[完整指南](https://riemannchow.github.io/RiemannDB/zh/#security)

## 可靠性与恢复

首次打开 v0.1 至 v0.9 数据库会单向升级到格式 7，v0.1 还需读取附件建立校验值。升级前请关闭数据库并另存原文件。SQLite 会在重开时恢复未完成的日志，设备的文件系统和存储介质须正确执行刷盘请求。

写入时传入 `source` 和 `event_id`，相同内容的重试会返回原 ID，内容不同则抛出 `EventConflictError`。事件被删除后，从首次入库起算的重试保护期内（默认 30 天）会抛出 `EventGoneError`。删除当前事实后，只有严格更新的观测才能再次成为当前值。

使用 `db.health_check()` 查看状态，`db.check_integrity()` 做深度检查。用 `db.backup("snapshot.db")` 和 `MemoryDB.restore("snapshot.db", "restored.db")` 备份与恢复。两者在发布到新路径前都会验证快照，需要文件系统支持硬链接。用 `db.rebuild_indexes()` 修复全文与空间索引。原始数据损坏时应从独立、已校验的备份恢复。[恢复指南](https://riemannchow.github.io/RiemannDB/zh/#recovery)

恢复会生成新的发送端 ID。重新配对前请先[核对旧数据流](https://riemannchow.github.io/RiemannDB/zh/#sync)，避免重复投票。

## Jetson、Raspberry Pi 与 ROS 2

提供 ROS 2 录制节点，接收 <code>CompressedImage</code>、<code>Odometry</code> 和 <code>Imu</code>，通过有界队列写入本地数据库。安装 SDK 后，可在目标存储目录执行自检。只有实际检测到匹配的 ARM64 板型，严格验收才会通过。

在装有 ROS 2 的环境中先加载对应的 setup.bash，使用能导入 rclpy 的 Python 安装 SDK。可通过 `-p key_file:=/run/secrets/robot.key` 使用加密文件。缺省使用明文，录制前请确认话题和目录权限。[硬件接入指南](https://riemannchow.github.io/RiemannDB/zh/#hardware) · [ROS 2 配置与测试](integrations/ros2/README.zh-CN.md)

```bash
riemanndb-device --directory . --profile auto
riemanndb-ros2 --ros-args -p database:=robot.db -p robot_id:=rover
```

## 多设备离线同步

用 publish() 显式选定要共享的当前本地记录。先选证据，再选依赖它的结论。接收端用 sync_cursor() 续传，重复的包不会重复写入。传输由应用负责。同步包经过认证，但内容是明文，请使用受保护的通道或加密介质。 [同步示例](https://riemannchow.github.io/RiemannDB/zh/#sync)

## 运行监控与维护

在应用连接上调用 db.metrics() 获取各操作的累计耗时分布、失败次数和当前存储用量。db.prometheus() 返回可供采集的文本。指标不含记忆内容和来源名称，不会启动网络服务。 [运维指南](https://riemannchow.github.io/RiemannDB/zh/#operations)

```bash
riemanndb-admin status robot.db --database-bytes 536870912 --warn-at 0.85
riemanndb-admin metrics robot.db
riemanndb-admin backup robot.db snapshot.db
riemanndb-admin restore snapshot.db restored.db
riemanndb-admin check restored.db
```

## 设备资源管理

关注退役事件数 `retired_events` 和主文件剩余空间 `page_headroom_bytes`。后者包含可复用的数据页，文件系统可用空间需单独检查。设置主文件上限后，已占用页数达到 75% 时，写入端可移除重试记录的辅助索引，改为分批清理摘要。默认 30 天重试保护期保持不变。触及上限时捕获 `CapacityError`，暂停采集并执行维护，回收到期记录。若剩余数据和有效摘要仍需更多空间，请提高上限。

使用 `ResourceLimits` 控制每个连接的数据库页数上限、SQLite 缓存目标和 HNSW 预留预算。可选温数据和归档阶段，在保留附件原文的前提下分层压缩。`remember_many()` 原子提交一批记录。文件数据库可调用 `start_maintenance(interval_s=60, batch_size=64)` 分批维护，用 `resource_usage()` 检查分层和预算。[资源管理指南](https://riemannchow.github.io/RiemannDB/zh/#resources)

## 容量和运行边界

首次创建时可传入 `Policy(budget_bytes=64*1024*1024, half_life_s=2592000, cold_after_s=604800, forget_below=0.02)`。策略随库持久化，重开时省略即可。年龄从入库或最近强化开始计算，观测时间用于查询和冲突排序。固定记录 `pinned=True` 可防止自动删除，仍可被压缩、被新版替代或手动删除。写入无法满足预算时抛出 `CapacityError` 并回滚。

预算统计每条记录 128 字节固定估算、UTF-8 字段、向量和附件，排除 SQLite 页、日志和二级索引。预留磁盘余量，空闲且有临时空间时可用 `compact()` 回收闲置页。删除不等同于安全擦除。默认使用明文文件，请按设备的隐私要求配置文件权限与磁盘加密。

精确检索会扫描通过过滤条件的向量。默认关闭后台维护，空闲期可由应用主动调用 `maintain()`。写入和维护应放在非实时工作线程中。更多用法见[接口说明](https://riemannchow.github.io/RiemannDB/zh/#api)。

## 维护文档

英文主页位于 `docs/index.html`，中文位于 `docs/zh/index.html`。两种语言共用样式与交互脚本，无需构建。编辑后运行 `python3 -m unittest discover -v` 检查示例、锚点与资源。提交到主分支后，通过 `git subtree push --prefix docs origin gh-pages` 发布静态站点。

[端侧交付试点指南](PRODUCTION.md)
