# RiemannDB Studio · 本地记忆工作台

Install the SDK from this branch with `python -m pip install .`.
Run `riemanndb-studio robot.db` or try this disposable demo in a fresh directory.

```sh
python - <<'PY'
from riemanndb import MemoryDB
import time
with MemoryDB("studio-demo.db") as db:
    for i, label in enumerate(["Keys at the door", "Keys on the table", "Keys in the bag"]):
        db.remember(label, position=(i, i%2, i/3), fact="keys", episode="arrival",
                    source="camera", observed_at=time.time()-60*(3-i))
PY
python -m riemanndb.studio studio-demo.db
```

Open the printed private URL locally. Stop with Ctrl+C. Supply several trusted
database paths to switch devices. Use --key-file for files sharing one key.
Start separate instances for different users. Anyone with the URL on this host
can read the selected databases, including metadata and media. Keep it private.
Do not proxy or expose the server to a network.

Search matches all whitespace-separated caption fragments (ASCII case
insensitive). Episode, frame, fact and modality are exact filters. Search again
to refresh. Pagination uses offsets on live data, so concurrent writes can
shift page boundaries. The 3D plot uses the selected frame on this page and
an orthographic projection centered on the bounding box. Click a point or
evidence node to inspect it. Replay steps from oldest to newest on this page
every two seconds. Play supported audio and video manually. Media is served
whole for records up to 32 MiB. The retention panel shows current strength,
not a historical log. No model, remote fleet control or write operations.

安装后执行 `riemanndb-studio robot.db`，打开终端显示的本机私有地址。
可传入多个数据库切换设备。搜索支持中文子串和空格分词，字段精确匹配。
每页最多 100 条，地图仅显示同一坐标系的数据。回放按时间正序切换，
音视频需手动播放。仅供本机受信用户使用，勿分享地址或转发端口。

Vector inspector accepts a JSON array and embedding space. It displays exact top-10
IDs and server query time. Large spaces may take time to scan. The vector stays in
the local request body. 检索调试器按向量空间执行精确查询，显示前十个 ID 和耗时。
