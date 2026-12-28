# Support and enterprise evaluations · 支持与企业试用

Use [Issues](https://github.com/RiemannChow/RiemannDB/issues/new/choose) for
reproducible defects and feature requests. Include version, backend, platform,
workload and a synthetic example. See [SECURITY.md](SECURITY.md) for private
disclosure. Never post media, database files, keys, Studio URLs or customer logs.
Community support is best effort. No response time or on-call service is promised.

普通问题通过 Issues 提交，请附环境、版本和最小模拟示例。漏洞请私下报告。
不要公开数据库、密钥、工作台地址或客户数据。社区支持没有响应时限承诺。

## Pilot scope · 试点范围

For an enterprise evaluation open an issue titled "Enterprise evaluation"
with a non-confidential use case and request a private follow-up. Agree on a
private channel before discussing customers, devices or commercial details.
Potential work includes integration, offline packaging, training, performance
validation and maintenance. Scope, price, response times and escalation require
a separate written agreement. No hosted service or enterprise SKU is implied.

企业试点可用 “Enterprise evaluation” 作为标题，说明非保密需求并申请私下沟通。
集成、离线交付、培训、性能验收和维护需单独约定范围、报价、响应时间和升级流程。
本页不提供托管服务或已定价的企业版本。

## Joint acceptance record · 联合验收清单

| Topic / 项目 | Evidence to agree / 双方确认的证据 |
| --- | --- |
| Fleet / 硬件 | Board model, firmware, OS, power mode, storage and available RAM / 板型、系统、功耗模式、存储与内存 |
| Workload / 负载 | Vector dimensions, models, payloads, concurrency, retention / 维度、模型、媒体、并发与保留策略 |
| Reliability / 可靠性 | Sustained run log, restart drill, maximum data loss and restore time / 耐久日志、重启演练、可接受丢失窗口与恢复时间 |
| Security / 安全 | Host access, encryption keys, backups and deletion owner / 访问权限、密钥、备份和删除责任人 |
| Handoff / 交付 | Signed-off versions, checksums, rollback artifacts, contacts and dates / 版本、校验文件、回滚包、联系人与日期 |

A deployment owner should stop ingestion during suspected corruption and
preserve trusted snapshots. For a reproducible defect provide affected versions,
impact, last successful backup and redacted reproduction privately. Do not assume
a hosted runner result predicts a particular robot. Review [LICENSE](LICENSE) and
third-party notices for the selected package and model set.

疑似损坏时先停写并保留可信快照。私下说明影响版本、范围和最近成功备份。
以实际设备验收为准，核对所选软件包和模型的许可及第三方声明。
