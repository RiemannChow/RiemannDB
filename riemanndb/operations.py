"""Local, verified backup rotation and offline copy-based upgrades."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from .database import MemoryDB
from .model import finite


def diagnose(source, key, warn_at, free_bytes):
    if not 0 < finite(warn_at, "warn_at") <= 1 or free_bytes < 0:
        raise ValueError("invalid threshold")
    with MemoryDB(source, key=key, read_only=True) as db:
        health = db.health_check()
        gauges = db.metrics()["gauges"]
        sample = db.storage_forecast()
    free = shutil.disk_usage(source.parent).free
    alerts = [
        name
        for name, flag in (
            ("quick_check", not health["ok"]),
            ("logical_capacity", gauges["budget_ratio"] >= warn_at),
            (
                "physical_capacity",
                gauges.get("page_limit_ratio", 0) >= warn_at or sample["pressure"],
            ),
            ("disk_free", free < free_bytes),
        )
        if flag
    ]
    return {
        "ok": health["ok"],
        "alerts": alerts,
        "disk_free_bytes": free,
        "usable_page_bytes": sample["available"],
        "withdrawals": gauges["withdrawal_markers"],
        "retry_guards": gauges["retired_events"],
    }


def drill(snapshot, directory, key):
    with tempfile.TemporaryDirectory(dir=directory) as folder:
        target = MemoryDB.restore(snapshot, Path(folder) / "trial.db", key=key)
        with MemoryDB(target, key=key) as db:
            db.check_integrity()
            return db.stats()["records"]


def protect(source, root, key, keep):
    """One job per source. Prune only this replica's verified, managed backups."""
    if keep < 1:
        raise ValueError("keep must be positive")
    if not source.is_file() or not source.stat().st_size:
        raise FileNotFoundError("source unavailable")
    with MemoryDB(source, key=key, auto_migrate=False) as db:
        directory = root / db.replica_id
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("unexpected backup directory")
        stem = f"snapshot-{time.time_ns()}-{uuid.uuid4().hex}"
        snapshot = db.backup(directory / (stem + ".db"), key=key)
    rows = drill(snapshot, directory, key)
    # Unverified files have no receipt and never push out the last good copy.
    receipt = directory / (stem + ".verified")
    with receipt.open("x") as handle:
        handle.write(str(rows))
        handle.flush()
        os.fsync(handle.fileno())
    earlier = sorted(
        (
            p
            for p in directory.glob("snapshot-*.verified")
            if p != receipt
            and re.fullmatch(r"snapshot-[0-9]+-[0-9a-f]{32}\.verified", p.name)
            and p.is_file()
            and not p.is_symlink()
            and p.with_suffix(".db").is_file()
        ),
        key=lambda p: p.stat().st_mtime_ns,
        reverse=True,
    )
    for old in earlier[keep - 1 :]:
        old.with_suffix(".db").unlink()
        old.unlink()
    return {
        "ok": True,
        "restore_verified": True,
        "records": rows,
        "pruned": max(0, len(earlier) + 1 - keep),
    }


def _digest(path):
    for suffix in ("-wal", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise RuntimeError("stop writers and checkpoint before changing slots")
    result = hashlib.sha256()
    with path.open("rb") as handle:
        while data := handle.read(1 << 20):
            result.update(data)
    return result.hexdigest()


def rollout(source, directory, key):
    """With writers stopped, prepare a verified copy. Source stays with its old reader."""
    original = source.resolve(strict=True)
    before = _digest(original)
    directory.mkdir(mode=0o700)
    candidate = MemoryDB.upgrade(original, directory / "next.db", key=key)
    if before != _digest(original):
        raise RuntimeError("source changed during rollout")
    with (directory / "state.json").open("x") as handle:
        json.dump(
            {"source": str(original), "before": before, "after": _digest(candidate)}, handle
        )
        handle.flush()
        os.fsync(handle.fileno())
    (directory / "current.db").symlink_to("next.db")


def rollback(directory, key):
    """Switch the managed link only if neither side changed since rollout."""
    active = directory / "current.db"
    candidate = directory / "next.db"
    if not active.is_symlink() or os.readlink(active) != "next.db" or candidate.is_symlink():
        raise ValueError("not an active upgrade")
    state = json.loads((directory / "state.json").read_text())
    original = Path(state["source"])
    if _digest(candidate) != state["after"] or _digest(original) != state["before"]:
        raise RuntimeError("reconcile writes before rollback")
    # Verify that this SDK can still read and upgrade the original without changing it.
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        MemoryDB.upgrade(original, Path(tmp) / "verify.db", key=key)
        link = Path(tmp) / "rollback"
        link.symlink_to(original)
        os.replace(link, active)
