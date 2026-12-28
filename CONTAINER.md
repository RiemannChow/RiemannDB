# Offline administration · 离线部署

Build the Python-only CLI with `docker build -t riemanndb:local .` or download
the offline-linux-amd64 artifact from a trusted Offline container run. Verify
its source and transfer both files to an x86_64 Linux host. In a new directory
containing a closed, non-sensitive database named robot.db, run

```sh
sha256sum -c SHA256SUMS
docker load -i riemanndb-amd64.tar.gz
docker run --rm --network none --read-only -v "$PWD:/data:ro" riemanndb:local status robot.db
```

Grant UID 10001 read access. Mount a dedicated directory with any required
sidecars. Use a writable destination only for authorized maintenance.
This image contains the Python core without native acceleration or SQLCipher.
For ARM64 or native acceleration, use the matching Offline SDK artifact,
verify SHA256SUMS, then run
`python -m pip install --no-index --find-links . 'riemanndb[native]'`.

镜像仅含 Python 核心和管理命令。先核对来源和摘要，再离线导入。
只读挂载独立目录，确保 UID 10001 可读取数据库和必要的日志文件。
ARM64 或原生检索请使用对应架构的离线 wheel 包。
