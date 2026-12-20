"""Board-aware budgets and a disposable on-device storage acceptance test."""

from __future__ import annotations

import argparse
import json
import os
import platform
import stat
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .database import MemoryDB
from .model import Policy
from .resources import ResourceLimits

MIB = 1024**2


@dataclass(frozen=True)
class DeviceProfile:
    name: str
    budget_mib: int
    limits: ResourceLimits
    queue_depth: int
    max_image_bytes: int

    def open(self, path, *, key=None):
        file = Path(path)
        policy = None
        if not file.exists() or file.stat().st_size == 0:
            policy = Policy(
                budget_bytes=self.budget_mib * MIB,
                warm_after_s=3600,
                cold_after_s=86400,
                archive_after_s=30 * 86400,
            )
        return MemoryDB(file, key=key, limits=self.limits, policy=policy)


PROFILES = {
    "generic": DeviceProfile(
        "generic", 64, ResourceLimits(512 * MIB, 2 * MIB, 16 * MIB), 32, 2 * MIB
    ),
    "raspberry-pi": DeviceProfile(
        "raspberry-pi", 96, ResourceLimits(512 * MIB, 4 * MIB, 32 * MIB), 32, 2 * MIB
    ),
    "jetson": DeviceProfile(
        "jetson", 256, ResourceLimits(2048 * MIB, 16 * MIB, 128 * MIB), 64, 4 * MIB
    ),
}


def detect_board(model_path: Path = Path("/proc/device-tree/model")) -> str:
    try:
        model = model_path.read_bytes()[:512].decode("utf-8", "replace").lower()
    except OSError:
        return "generic"
    if "jetson" in model:
        return "jetson"
    if "raspberry pi" in model:
        return "raspberry-pi"
    return "generic"


def profile_for(name: str = "auto") -> DeviceProfile:
    selected = detect_board() if name == "auto" else name
    if selected not in PROFILES:
        raise ValueError("unknown device profile")
    return PROFILES[selected]


def read_key_file(path: str | Path) -> bytes:
    """Use an owner-only key file, never a key in ROS parameters or arguments."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or (
            os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077)
        ):
            raise PermissionError("use an owner-only regular key file")
        key = stream.read(33)
        if len(key) != 32:
            raise ValueError("key file must contain exactly 32 raw bytes")
        return key


def probe(directory, profile="auto", *, require_board=False, key=None) -> dict:
    """Run real writes against the target filesystem, leaving live data untouched."""
    detected = detect_board()
    chosen = profile_for(profile)
    arch = platform.machine()
    matched = detected != "generic" and detected == chosen.name and arch in ("aarch64", "arm64")
    if require_board and not matched:
        raise RuntimeError("requested board was not detected on ARM64")
    with tempfile.TemporaryDirectory(prefix="riemanndb-probe-", dir=directory) as tmp:
        path = Path(tmp) / "sensor.db"
        start = time.monotonic()
        with chosen.open(path, key=key) as db:
            row = db.remember(
                "door",
                modality="image",
                payload=b"probe",
                source="probe",
                event_id="1",
                vector=[1, 0],
                position=(1, 2, 3),
            )
            db.remember_many({"text": "background", "vector": [0, 1]} for _ in range(128))
            if db.backend == "rust":
                db.build_vector_index(persist=True)
            snapshot = db.backup(Path(tmp) / "backup.db")
        restored = MemoryDB.restore(snapshot, Path(tmp) / "restore.db", key=key)
        with chosen.open(restored, key=key) as db:
            indexed = db.backend == "rust"
            if indexed:
                db.load_vector_index()
            matches = db.search(
                "door",
                vector=[1, 0],
                near=(1, 2, 3),
                radius=0,
                approximate=indexed,
                ef_search=64,
                limit=1,
                reinforce=False,
            )
            if not matches or matches[0].id != row or db.read_payload(row) != b"probe":
                raise RuntimeError("storage probe returned the wrong observation")
            db.check_integrity()
            return {
                "ok": True,
                "arch": arch,
                "detected": detected,
                "profile": chosen.name,
                "board_matched": matched,
                "backend": db.backend,
                "encrypted": key is not None,
                "elapsed_ms": round((time.monotonic() - start) * 1000, 2),
                "usage": db.resource_usage(),
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--profile", choices=["auto", *PROFILES], default="auto")
    parser.add_argument("--require-board", action="store_true")
    parser.add_argument("--key-file", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            probe(
                args.directory,
                args.profile,
                require_board=args.require_board,
                key=read_key_file(args.key_file) if args.key_file else None,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
