"""Board-only durability witness. External test equipment records power events."""

from __future__ import annotations

import argparse
import json
import platform
from pathlib import Path
from uuid import UUID

from . import MemoryDB, __version__
from .device import detect_board


def identity(board):
    if (
        board not in ("jetson", "raspberry-pi")
        or detect_board() != board
        or platform.machine() not in ("aarch64", "arm64")
    ):
        raise RuntimeError("requested ARM64 board not detected")
    return str(UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()))


def _rows(start, batch):
    for i in range(start, start + batch):
        yield {
            "text": f"witness {i}",
            "event_id": str(i),
            "payload": i.to_bytes(8, "big") * 128,
            "pinned": True,
            "source": "durability",
        }


def write(path, board, batches, emit):
    """Use a new disposable file. Emit a receipt only after a batch commits."""
    boot = identity(board)
    if type(batches) is not int or not 1 <= batches <= 2048:
        raise ValueError("expected 1 to 2048 batches")
    with path.open("xb"):
        pass
    with MemoryDB(path) as db:
        for i in range(batches):
            keys = db.remember_many(_rows(i * 16 + 1, 16))
            emit(
                {
                    "stage": "committed",
                    "board": board,
                    "boot": boot,
                    "version": __version__,
                    "replica": db.replica_id,
                    "through": keys[-1],
                }
            )


def verify(path, board, receipt):
    boot = identity(board)
    if (
        receipt["stage"] != "committed"
        or receipt["board"] != board
        or receipt["version"] != __version__
        or str(UUID(receipt["boot"])) == boot
    ):
        raise ValueError("expected a matching witness from a previous boot")
    through = receipt["through"]
    if (
        type(through) is not int
        or through < 16
        or through % 16
        or not path.is_file()
        or not path.stat().st_size
    ):
        raise ValueError("invalid acknowledgement or missing database")
    with MemoryDB(path, auto_migrate=False) as db:
        if db.replica_id != receipt["replica"]:
            raise ValueError("wrong test file")
        db.check_integrity()
        count = db.stats()["records"]
        if count < through or count % 16:
            raise RuntimeError("missing committed batch or partial tail")
        for i, row in enumerate(_rows(1, count), start=1):
            memory = db.get(i)
            if (
                memory is None
                or memory.text != row["text"]
                or db.read_payload(i) != row["payload"]
            ):
                raise RuntimeError("witness mismatch")
        return {
            "ok": True,
            "stage": "reopened",
            "board": board,
            "version": __version__,
            "acknowledged": through,
            "recovered": count,
            "new_boot": True,
            "power_event": "requires external evidence",
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["write", "verify"])
    parser.add_argument("database", type=Path)
    parser.add_argument("--board", choices=["raspberry-pi", "jetson"], required=True)
    parser.add_argument("--batches", type=int, default=1024)
    parser.add_argument(
        "--receipt", type=Path, help="last complete JSON receipt saved off board"
    )
    args = parser.parse_args(argv)

    def emit(row):
        print(json.dumps(row, sort_keys=True), flush=True)

    try:
        if args.action == "write":
            write(args.database, args.board, args.batches, emit)
        else:
            if args.receipt is None:
                raise ValueError("missing receipt")
            emit(verify(args.database, args.board, json.loads(args.receipt.read_text())))
    except Exception as error:  # noqa: BLE001 - report bounded error labels
        emit({"ok": False, "error": type(error).__name__})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
