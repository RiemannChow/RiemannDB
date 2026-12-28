# Five offline walkthroughs · 五个离线示例

Run from the repository root with Python 3.10+. 在仓库根目录执行，无需模型或联网。

| Command | Result | Pipeline |
| --- | --- | --- |
| python -m examples.applications home | keys on desk | New position → fact replacement → radius search / 空间检索 |
| python -m examples.applications assistant | Offer coffee | Preference → restart → read-only retrieval / 偏好记忆 |
| python -m examples.applications rag | [2] Reset switch is blue | Shared sample vectors → image retrieval → cited context / 多模态检索 |
| python -m examples.applications replay | frame 1, frame 2, frame 3 | Out-of-order frames → reopen → episode replay / 时序回放 |
| python -m examples.applications ros | /camera/image/compressed | ROS-shaped fixture → mapping → idempotent retry / 重试去重 |

Add `--save demo.db` to retain a new file, then `riemanndb-studio demo.db`
after installing the SDK. Existing destinations are refused. Media and
embeddings are fixtures. For live capture see [ROS 2](../integrations/ros2/README.md).
使用全新路径保存演示库，避免覆盖现有文件。示例使用模拟消息和向量，不启动真实传感器。
