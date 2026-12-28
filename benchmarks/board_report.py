"""Validate endurance evidence and render a portable, bilingual board report."""

import argparse
import hashlib
import json
import math
from pathlib import Path


def validate(records, power=None):
    if len(records) < 2:
        raise ValueError("missing checkpoints")
    last = records[-1]
    board = last["profile"]
    if (
        board not in ("jetson", "raspberry-pi")
        or last["stage"] != "complete"
        or last["ok"] is not True
        or last["violations"]
        or last["target_s"] < 259200
    ):
        raise ValueError("a passing 72-hour run is required")
    prev = 0
    for i, row in enumerate(records):
        now = row["elapsed_s"]
        if (
            row["profile"] != board
            or row["detected"] != board
            or row["board_matched"] is not True
            or row["arch"] not in ("arm64", "aarch64")
            or not row["production_retention"]
            or row["version"] != last["version"]
            or row["target_s"] != last["target_s"]
            or not math.isfinite(now)
            or not 0 <= now - prev <= 180
            or (i < len(records) - 1 and row["stage"] != "checkpoint")
        ):
            raise ValueError("inconsistent checkpoint sequence")
        prev = now
    if prev < last["target_s"] or last["max_gap_s"] > 120:
        raise ValueError("incomplete endurance trial")
    result = {
        "Board / 设备": board,
        "SDK": last["version"],
        "Backend / 后端": last["backend"],
        "Hours / 小时": round(prev / 3600, 3),
        "Rows/s / 每秒写入": last["rows_s"],
        "Worst sampled P99 (ms) / 最慢窗口": last["worst_sample_p99_ms"],
        "Peak SQLite pages (bytes) / 页占用峰值": last["peak_sampled_page_bytes"],
    }
    if board == "jetson":
        if not power or power["samples"] < prev * 0.9 or power["seconds"] < prev:
            raise ValueError("incomplete power capture")
        result["Mean input (mW) / 平均输入功率"] = power["mean_input_mw"]
        result["Peak system RAM (MB) / 系统内存峰值"] = power["peak_system_ram_mb"]
    for v in list(result.values())[3:]:
        if not math.isfinite(v) or v <= 0:
            raise ValueError("invalid measurement")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--power", type=Path)
    args = parser.parse_args()
    raw = args.log.read_bytes()
    data = validate(
        [json.loads(line) for line in raw.splitlines()],
        json.loads(args.power.read_text()) if args.power else None,
    )
    print("# Board endurance / 真机耐久测试\n\n| Metric / 指标 | Value / 结果 |\n|---|---|")
    for name, value in data.items():
        print(f"| {name} | {value} |")
    print("\nEndurance SHA256", hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    main()
