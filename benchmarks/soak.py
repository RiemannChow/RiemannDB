"""Exercise repeated device restarts, concurrent reads and bounded maintenance."""

import argparse
import json
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from riemanndb import MemoryDB, Policy, ResourceLimits, __version__


def run(path, cycles):
    policy = Policy(
        budget_bytes=2 << 20,
        warm_after_s=15,
        cold_after_s=60,
        archive_after_s=180,
        half_life_s=240,
    )
    limits = ResourceLimits(database_bytes=32 << 20, cache_bytes=1 << 20, index_bytes=8 << 20)
    start = time.monotonic()
    now = 0
    peaks = 0
    passes = 0
    done = threading.Event()

    def read():
        count = 0
        with MemoryDB(path, clock=lambda: now, limits=limits) as reader:
            while not done.wait(0.02):
                hits = reader.search("frame", limit=1, reinforce=False)
                if hits and hits[0].text != "frame":
                    raise AssertionError("invalid snapshot")
                count += 1
        return count

    with MemoryDB(path, clock=lambda: now, policy=policy, limits=limits) as db:
        db.remember("anchor", pinned=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reader = pool.submit(read)
        try:
            for cycle in range(cycles):
                now = cycle * 15
                with MemoryDB(path, clock=lambda now=now: now, limits=limits) as db:
                    db.start_maintenance(interval_s=0.01, batch_size=64)
                    events = [
                        {
                            "text": "frame",
                            "payload": b"frame" * 256,
                            "vector": [1, i + 1],
                            "source": "cam",
                            "event_id": f"{cycle}-{i}",
                        }
                        for i in range(64)
                    ]
                    keys = db.remember_many(events)
                    assert keys == db.remember_many(events)
                    db.maintain(max_rows=64)
                    assert db.get(1).pinned and db.read_payload(keys[0]) == events[0]["payload"]
                    usage = db.resource_usage()
                    if cycle % 20 == 0:
                        deadline = time.monotonic() + 10
                        while not usage["maintenance_passes"]:
                            if time.monotonic() > deadline:
                                raise AssertionError("no background pass completed")
                            time.sleep(0.01)
                            usage = db.resource_usage()
                    peaks = max(peaks, usage["page_bytes"])
                    passes += usage["maintenance_passes"]
                    assert db.stats()["used_bytes"] <= policy.budget_bytes
                    if cycle % 20 == 0:
                        assert db.check_integrity()
        finally:
            done.set()
    with MemoryDB(path, clock=lambda: now, limits=limits) as db:
        assert db.check_integrity()
        report = db.stats()
    return {
        "version": __version__,
        "cycles": cycles,
        "simulated_seconds": now,
        "wall_seconds": round(time.monotonic() - start, 3),
        "observations": 64 * cycles,
        "concurrent_queries": reader.result(),
        "peak_observed_page_bytes": peaks,
        "worker_passes_observed": passes,
        "final": report,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles", type=int, default=100)
    args = parser.parse_args()
    if args.cycles <= 0:
        parser.error("cycles must be positive")
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(Path(tmp) / "soak.db", args.cycles), indent=2))
