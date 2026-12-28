"""Inspect and maintain a local RiemannDB file. No network listener."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import operations
from .database import MemoryDB
from .device import read_key_file
from .metrics import page_metrics, prometheus


def _parser():
    parser = argparse.ArgumentParser(prog="riemanndb-admin", description=__doc__)
    parser.add_argument(
        "--audit", action="store_true", help="write JSON audit events to stderr"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd, help_text in (
        ("diagnose", "read-only health and space alerts"),
        ("protect", "make and restore-test periodic snapshots"),
        ("drill", "restore and check a backup in a disposable directory"),
        ("rollout", "prepare a new offline database slot"),
        ("rollback", "revert an unchanged offline rollout directory"),
        ("storage", "main file page breakdown and shared budget"),
        ("status", "read-only quick check, capacity and counts"),
        ("metrics", "read-only Prometheus storage gauges"),
        ("check", "verify indexes, checksums and database invariants"),
        ("backup", "write a verified snapshot to a new file"),
        ("restore", "restore a trusted backup to a new file"),
        ("upgrade", "upgrade a trusted database into a new, verified file"),
        ("maintain", "run a retention pass including expiry and eviction"),
        ("rebuild", "recreate text and spatial indexes"),
        ("compact", "return unused pages to the filesystem"),
    ):
        sub = commands.add_parser(cmd, help=help_text, description=help_text)
        sub.add_argument("database", type=Path)
        sub.add_argument(
            "--key-file", type=Path, help="owner-only file containing 32 raw bytes"
        )
        if cmd == "diagnose":
            sub.add_argument("--warn-at", type=float, default=0.85)
            sub.add_argument("--min-free-bytes", type=int, default=0)
        if cmd == "protect":
            sub.add_argument("--keep", type=int, default=7)
            sub.add_argument("--interval", type=int, default=86400)
            sub.add_argument("--cycles", type=int, default=1, help="0 repeats until stopped")
        if cmd in ("backup", "restore", "upgrade", "protect", "drill", "rollout"):
            sub.add_argument("destination", type=Path)
        if cmd == "backup":
            sub.add_argument("--destination-key-file", type=Path)
        if cmd in ("metrics", "status"):
            sub.add_argument(
                "--database-bytes", type=int, help="writer's main file limit for reporting only"
            )
        if cmd == "status":
            sub.add_argument(
                "--warn-at",
                type=float,
                metavar="RATIO",
                help="exit 3 at or above this fraction of the logical budget or supplied page limit",
            )
        if cmd == "maintain":
            sub.add_argument("--max-rows", type=int, default=64)
    return parser


def _run(args):
    if args.command != "rollback" and (
        not args.database.is_file() or not args.database.stat().st_size
    ):
        raise FileNotFoundError("expected a nonempty database")
    key = read_key_file(args.key_file) if args.key_file else None
    cmd = args.command
    if cmd == "diagnose":
        result = operations.diagnose(args.database, key, args.warn_at, args.min_free_bytes)
        return result, (1 if not result["ok"] else 3 if result["alerts"] else 0)
    if cmd == "protect":
        if args.cycles < 0 or args.interval < 1:
            raise ValueError("invalid schedule")
        cycles = 0
        while True:
            result = operations.protect(args.database, args.destination, key, args.keep)
            cycles += 1
            if cycles == args.cycles:
                return result, 0
            print(json.dumps(result, sort_keys=True), flush=True)
            time.sleep(args.interval)
    if cmd == "drill":
        return {
            "ok": True,
            "records": operations.drill(args.database, args.destination, key),
        }, 0
    if cmd == "rollout":
        operations.rollout(args.database, args.destination, key)
        return {"ok": True, "active": "candidate"}, 0
    if cmd == "rollback":
        operations.rollback(args.database, key)
        return {"ok": True, "active": "original"}, 0
    if cmd in ("restore", "upgrade"):
        copy = MemoryDB.upgrade if cmd == "upgrade" else MemoryDB.restore
        copy(args.database, args.destination, key=key)
        return {"ok": True}, 0
    readonly = cmd in ("status", "metrics", "storage")
    with MemoryDB(args.database, key=key, read_only=readonly, auto_migrate=False) as db:
        if cmd == "storage":
            return db.storage_report(), 0
        if readonly:
            snapshot = db.metrics()
            gauges = snapshot["gauges"]
            # A new CLI connection cannot observe another process's runtime counters.
            for label in (
                "index_reserved_bytes",
                "maintenance_running",
                "maintenance_failed",
                "maintenance_passes",
            ):
                del gauges[label]
            if args.database_bytes is not None:
                page_metrics(
                    gauges,
                    int(db._db.execute("PRAGMA page_size").fetchone()[0]),
                    min(
                        args.database_bytes, gauges.get("page_limit_bytes", args.database_bytes)
                    ),
                )
            if cmd == "metrics":
                return prometheus(snapshot), 0
            health = db.health_check()
            warning = args.warn_at is not None and gauges["budget_ratio"] >= args.warn_at
            pressure = (
                args.warn_at is not None and gauges.get("page_limit_ratio", 0) >= args.warn_at
            )
            return {
                "ok": health["ok"],
                "encrypted": health["encrypted"],
                "schema_version": health["schema_version"],
                "journal_mode": health["journal_mode"],
                "budget_warning": warning,
                "page_warning": pressure,
                "gauges": gauges,
            }, (1 if not health["ok"] else 3 if warning or pressure else 0)
        if cmd == "backup":
            target = (
                read_key_file(args.destination_key_file) if args.destination_key_file else None
            )
            db.backup(args.destination, key=target)
        elif cmd == "check":
            db.check_integrity()
        elif cmd == "maintain":
            return {"ok": True, "maintenance": db.maintain(max_rows=args.max_rows)}, 0
        elif cmd == "rebuild":
            db.rebuild_indexes()
        elif cmd == "compact":
            db.compact()
        return {"ok": True}, 0


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "status" and args.warn_at is not None and not 0 < args.warn_at <= 1:
        parser.error("--warn-at must be in (0,1]")

    def audit(stage, status=None):
        if args.audit:
            print(
                json.dumps(
                    {
                        "event": "riemanndb.admin",
                        "time": time.time(),
                        "command": args.command,
                        "stage": stage,
                        "status": status,
                    }
                ),
                file=sys.stderr,
                flush=True,
            )

    audit("start")
    try:
        report, code = _run(args)
    except Exception as error:  # noqa: BLE001 - redact paths, values and SQL at CLI boundary
        audit("finish", 1)
        print(
            json.dumps({"ok": False, "command": args.command, "error": type(error).__name__}),
            file=sys.stderr,
        )
        return 1
    audit("finish", code)
    if isinstance(report, str):
        sys.stdout.write(report)
    else:
        print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
