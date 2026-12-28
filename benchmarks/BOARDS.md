# Board acceptance · 真机验收

| Target | Evidence | Decision |
| --- | --- | --- |
| Jetson | No physical device capture | Pending / 待实测 |
| Raspberry Pi | No physical device capture | Pending / 待实测 |

Run from the checkout with the matching native extension on a dedicated test
volume. Estimate wear and reserve disk first. Do not run on production data.
Record device model, firmware, cooling, power mode, filesystem, storage and SDK
commit with every report. Hosted ARM tests do not establish board readiness.

## Jetson

```sh
python -m benchmarks.jetson_power jetson-run --seconds 259200 > jetson-power.json
python -m benchmarks.board_report jetson-run/endurance.jsonl --power jetson-power.json > jetson.md
```

## Raspberry Pi

```sh
mkdir pi-run
python -m riemanndb.endurance --directory pi-run --profile raspberry-pi --require-board --duration 72h --production-retention > pi.jsonl
python -m benchmarks.board_report pi.jsonl > pi.md
```

Only publish successful command outputs after reviewing raw files and provenance.
Validation checks consistency, not authenticity. Collect Pi power separately with
a calibrated meter. Never infer RAM from SQLite page bytes.

在独立测试盘运行，预估写入寿命与空间。保留原始日志、板卡型号、固件、
散热、供电模式和提交号。工具只核验日志一致性，发布前人工复核来源。
树莓派功耗需独立仪表测量。缺少真机报告时维持待测状态。
