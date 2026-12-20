"""Sustained ingestion on disposable files using elapsed time and actual board detection."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import tempfile
import time
from collections import deque
from pathlib import Path

from . import MemoryDB, Policy, __version__
from .device import probe, profile_for
from .model import finite

DURATIONS = {"24h": 86400, "72h": 259200, "7d": 604800}


def wear_value(path):
    """Read a monotonic integer in the vendor tool's native units."""
    value = int(Path(path).read_text().strip())
    if value < 0:
        raise ValueError("negative wear counter")
    return value


def _temperature():
    values = []
    for entry in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            values.append(int(entry.read_text().strip()) / 1000)
        except (OSError, ValueError):
            continue
    return max(values, default=None)


def _quantile(values, p):
    return round(values[math.ceil(p * len(values)) - 1], 3)


def run(
    directory,
    *,
    seconds,
    batch=8,
    hz=2,
    profile="auto",
    require_board=False,
    payload_bytes=1024,
    checkpoint=60,
    emit=None,
    max_p99_ms=None,
    min_rows_s=None,
    wear_counter=None,
    max_wear_delta=None,
    production_retention=False,
):
    """Report commit latency over the most recent 4096 batches. Zero Hz saturates the writer."""
    for value in (seconds, checkpoint):
        if finite(value, "interval") <= 0:
            raise ValueError("interval must be positive")
    if not 0 <= finite(hz, "rate") <= 100000 or (0 < hz < 0.1):
        raise ValueError("expected 0 or a rate between 0.1 and 100000")
    if (
        type(batch) is not int
        or not 1 <= batch <= 1024
        or type(payload_bytes) is not int
        or not 0 <= payload_bytes <= 4 << 20
        or batch * payload_bytes > 32 << 20
    ):
        raise ValueError("invalid batch or payload size")
    for cutoff in (max_p99_ms, min_rows_s):
        if cutoff is not None and finite(cutoff, "threshold") <= 0:
            raise ValueError("thresholds must be positive")
    if max_wear_delta is not None and (wear_counter is None or max_wear_delta < 0):
        raise ValueError("expected a wear counter and nonnegative limit")
    baseline = last_wear = wear_value(wear_counter) if wear_counter is not None else None
    board = probe(directory, profile, require_board=require_board)
    selected = profile_for(board["profile"])
    info = {
        name: board[name]
        for name in ("arch", "detected", "profile", "board_matched", "backend")
    }
    info.update(
        version=__version__, target_s=seconds, batch=batch, hz=hz, payload_bytes=payload_bytes
    )
    # Bound live history in a multiday run. Keep the actual system clock for TTL.
    policy = Policy(
        budget_bytes=selected.budget_mib << 20,
        half_life_s=60,
        warm_after_s=10,
        cold_after_s=60,
        archive_after_s=120,
        retry_window_s=300,
    )
    if production_retention:
        policy = Policy(
            budget_bytes=selected.budget_mib << 20,
            warm_after_s=3600,
            cold_after_s=86400,
            archive_after_s=30 * 86400,
        )
    info["production_retention"] = production_retention
    payload = os.urandom(payload_bytes)
    latencies = deque(maxlen=4096)
    commits = rows = 0
    worst = peak = longest_gap = 0
    with tempfile.TemporaryDirectory(prefix="riemanndb-endurance-", dir=directory) as tmp:
        path = Path(tmp) / "run.db"
        with MemoryDB(path, policy=policy, limits=selected.limits) as db:
            db.set_storage_budget(selected.limits.database_bytes, reserve_bytes=4 << 20)
            db.start_maintenance(interval_s=10, batch_size=256)
            anchor = db.remember("anchor", pinned=True)
            start = last = next_due = time.monotonic()
            next_report = start + checkpoint
            while True:
                if hz:
                    time.sleep(max(0, next_due - time.monotonic()))
                now = time.monotonic()
                next_due = now + 1 / hz if hz else now
                events = [
                    {
                        "text": "frame",
                        "event_id": str(rows + i),
                        "source": "sensor",
                        "payload": payload,
                        "vector": [1, i + 1],
                        "metadata": {"batch": commits},
                        "position": (i, 0, 1),
                    }
                    for i in range(batch)
                ]
                before = time.monotonic()
                keys = db.remember_many(events)
                after = time.monotonic()
                latencies.append((after - before) * 1000)
                longest_gap = max(longest_gap, after - last)
                last = after
                rows += batch
                commits += 1
                final = after - start >= seconds or (hz and next_due - start >= seconds)
                if not final and after < next_report:
                    continue
                if db.read_payload(keys[-1]) != payload or not db.get(anchor).pinned:
                    raise RuntimeError("read-back failed")
                db.check_integrity()
                gauges = db.metrics()["gauges"]
                peak = max(peak, gauges["page_bytes"])
                samples = sorted(latencies)
                worst = max(worst, _quantile(samples, 0.99))
                report = {
                    **info,
                    "commits": commits,
                    "rows": rows,
                    "elapsed_s": round(after - start, 3),
                    "sample_batches": len(samples),
                    "write_p50_ms": _quantile(samples, 0.5),
                    "write_p95_ms": _quantile(samples, 0.95),
                    "write_p99_ms": _quantile(samples, 0.99),
                    "worst_sample_p99_ms": worst,
                    "max_gap_s": round(longest_gap, 3),
                    "peak_sampled_page_bytes": peak,
                    "retired_events": gauges["retired_events"],
                    "free_disk_bytes": shutil.disk_usage(tmp).free,
                    "max_zone_c": _temperature(),
                }
                if wear_counter is not None:
                    current = wear_value(wear_counter)
                    if current < last_wear:
                        raise ValueError("wear counter regressed")
                    last_wear = current
                    report.update(
                        wear_start=baseline,
                        wear_delta=current - baseline,
                        max_wear_delta=max_wear_delta,
                    )
                if emit:
                    emit({**report, "stage": "checkpoint"})
                next_report = after + checkpoint
                if final:
                    time.sleep(max(0, start + seconds - time.monotonic()))
                    break
            elapsed = time.monotonic() - start
        with MemoryDB(path, limits=selected.limits) as reopened:
            reopened.check_integrity()
            if not reopened.get(anchor).pinned or reopened.read_payload(keys[-1]) != payload:
                raise RuntimeError("restart verification failed")
        reasons = []
        if max_wear_delta is not None and last_wear - baseline > max_wear_delta:
            reasons.append("wear")
        if max_p99_ms is not None and worst > max_p99_ms:
            reasons.append("p99")
        if min_rows_s is not None and rows / elapsed < min_rows_s:
            reasons.append("throughput")
        if longest_gap > 120:
            reasons.append("write_gap")
        return {
            **report,
            "elapsed_s": round(elapsed, 3),
            "rows_s": round(rows / elapsed, 2),
            "stage": "complete",
            "ok": not reasons and elapsed >= seconds,
            "violations": reasons,
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--duration", choices=DURATIONS)
    group.add_argument("--seconds", type=float)
    parser.add_argument(
        "--profile", default="auto", choices=["auto", "generic", "jetson", "raspberry-pi"]
    )
    parser.add_argument("--require-board", action="store_true")
    parser.add_argument("--wear-counter", type=Path)
    parser.add_argument("--max-wear-delta", type=int)
    parser.add_argument("--production-retention", action="store_true")
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--hz", type=float, default=2)
    parser.add_argument("--payload-bytes", type=int, default=1024)
    parser.add_argument("--checkpoint", type=float, default=60)
    parser.add_argument("--max-p99-ms", type=float)
    parser.add_argument("--min-rows-s", type=float)
    options = vars(parser.parse_args(argv))
    duration = options.pop("duration")
    if duration:
        options["seconds"] = DURATIONS[duration]

    def emit(record):
        print(json.dumps(record, sort_keys=True), flush=True)

    try:
        result = run(**options, emit=emit)
    except Exception as error:  # noqa: BLE001 - emit a bounded, content-free failure record
        emit({"stage": "failed", "ok": False, "error": type(error).__name__})
        return 1
    emit(result)
    return 0 if result["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
