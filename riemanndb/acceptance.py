"""Run a repeatable storage acceptance drill using only disposable files."""

from __future__ import annotations

import argparse
import json
import math
import secrets
import tempfile
import time
from pathlib import Path

from . import FORMAT_VERSION, __version__
from .database import MemoryDB
from .device import read_key_file
from .model import Policy, finite
from .retention import CapacityError


def _check(condition, stage):
    if not condition:
        raise RuntimeError(f"acceptance failed during {stage}")


def _p95(samples):
    return sorted(samples)[math.ceil(0.95 * len(samples)) - 1]


def _overflow(path, key):
    with MemoryDB(path, key=key, policy=Policy(budget_bytes=1024)) as db:
        db.remember("anchor", pinned=True)
        try:
            db.remember_many([{"text": "transient"}, {"text": "x" * 2048}])
        except CapacityError:
            pass
        else:
            raise RuntimeError("expected capacity rejection")
    with MemoryDB(path, key=key, auto_migrate=False) as db:
        _check(db.stats()["records"] == 1 and db.get(1).text == "anchor", "rollback")
        db.check_integrity()


def run(
    directory, *, cycles=20, backend="auto", key=None, max_write_ms=None, max_search_ms=None
):
    """Report nearest-rank latency for 16-row commits and individual lookups."""
    if type(cycles) is not int or not 1 <= cycles <= 1000:
        raise ValueError("cycles must be between 1 and 1000")
    for bound in (max_write_ms, max_search_ms):
        if bound is not None and finite(bound, "latency budget") <= 0:
            raise ValueError("latency budgets must be positive")
    secret = secrets.token_bytes(32)
    writes, searches = [], []
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="riemanndb-accept-", dir=directory) as tmp:
        root = Path(tmp)
        source, target = root / "sensor.db", root / "dock.db"
        _overflow(root / "pressure.db", key)
        options = {
            "backend": backend,
            "key": key,
            "auto_migrate": False,
            "clock": lambda: cycles * 16 + 1,
        }
        for cycle in range(cycles):
            # Reopen both sides between batches to exercise durable cursors and events.
            with MemoryDB(source, **options) as sensor, MemoryDB(target, **options) as dock:
                batch = [
                    {
                        "text": "frame 茶杯",
                        "modality": "image",
                        "payload": b"jpeg" * 256,
                        "vector": [1, i + 1],
                        "position": (i, cycle, 0),
                        "source": "cam",
                        "event_id": f"{cycle}-{i}",
                        "observed_at": cycle * 16 + i,
                    }
                    for i in range(16)
                ]
                t = time.perf_counter()
                keys = sensor.remember_many(batch)
                writes.append((time.perf_counter() - t) * 1000)
                _check(keys == sensor.remember_many(batch), "idempotence")
                claim = sensor.claim(
                    "cup",
                    "place",
                    str(cycle),
                    source="vision",
                    confidence=1,
                    observed_at=cycle * 16 + 15,
                    evidence=[keys[0]],
                )
                sensor.publish([*keys, claim])
                peer = sensor.replica_id
                packet = sensor.export_changes(after=dock.sync_cursor(peer), secret=secret)
                result = dock.apply_changes(packet, peer=peer, secret=secret)
                _check(result.inserted == 17 and result.skipped == 0, "sync")
                _check(
                    dock.apply_changes(packet, peer=peer, secret=secret).inserted == 0, "replay"
                )
                t = time.perf_counter()
                hits = dock.search(
                    "茶杯",
                    vector=[1, 1],
                    near=(0, cycle, 0),
                    radius=0,
                    since=cycle * 16,
                    until=cycle * 16,
                    reinforce=False,
                )
                searches.append((time.perf_counter() - t) * 1000)
                _check(
                    len(hits) == 1 and dock.read_payload(hits[0].id) == batch[0]["payload"],
                    "recall",
                )
                _check(dock.recall("cup", "place").value == str(cycle), "evidence")
        with MemoryDB(target, **options) as dock:
            dock.check_integrity()
            actual = dock.backend
            if actual == "rust":
                _check(dock.build_vector_index(persist=True) == cycles * 16, "index build")
            snapshot = dock.backup(root / "snapshot.db")
        restored = MemoryDB.restore(snapshot, root / "restored.db", key=key)
        with MemoryDB(restored, **options) as db:
            if actual == "rust":
                _check(db.load_vector_index() == cycles * 16, "index reload")
                _check(db.search(vector=[1, 1], approximate=True, reinforce=False), "ANN")
            _check(db.sync_cursor(peer) == result.cursor, "cursor restore")
            _check(db.stats()["records"] == cycles * 17, "restored count")
            _check(db.purge(1) == 2, "dependent purge")
            db.check_integrity()
        with MemoryDB(target, read_only=True, **options) as db:
            _check(db.get(1) is not None, "restore isolation")
            size = db.resource_usage()["page_bytes"]
    write, search = _p95(writes), _p95(searches)
    failures = []
    if max_write_ms is not None and write > max_write_ms:
        failures.append("write_p95_ms")
    if max_search_ms is not None and search > max_search_ms:
        failures.append("search_p95_ms")
    return {
        "ok": not failures,
        "over_budget": failures,
        "version": __version__,
        "format": FORMAT_VERSION,
        "backend": actual,
        "encrypted": key is not None,
        "cycles": cycles,
        "observations": cycles * 16,
        "batch_size": 16,
        "write_p95_ms": round(write, 6),
        "search_p95_ms": round(search, 6),
        "page_bytes": size,
        "elapsed_s": round(time.perf_counter() - start, 3),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="riemanndb-acceptance", description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--cycles", type=int, default=20)
    parser.add_argument("--backend", choices=("auto", "python", "rust"), default="auto")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--max-write-ms", type=float, help="p95 limit per batch of 16")
    parser.add_argument("--max-search-ms", type=float, help="p95 limit per filtered query")
    args = parser.parse_args(argv)
    try:
        result = run(
            args.directory,
            cycles=args.cycles,
            backend=args.backend,
            key=read_key_file(args.key_file) if args.key_file else None,
            max_write_ms=args.max_write_ms,
            max_search_ms=args.max_search_ms,
        )
    except Exception as error:  # noqa: BLE001 - return a machine-readable failure without paths
        print(json.dumps({"ok": False, "error": type(error).__name__}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
