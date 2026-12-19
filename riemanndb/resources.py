"""Connection-scoped limits and a single, stoppable maintenance worker."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass

from .model import finite
from .retention import CapacityError


@dataclass(frozen=True)
class ResourceLimits:
    """Byte budgets for this connection. SQLite cache size is a target."""

    database_bytes: int | None = None
    cache_bytes: int | None = None
    index_bytes: int | None = None

    def __post_init__(self):
        for name, value in vars(self).items():
            if value is not None and (type(value) is not int or not 0 < value < 2**63):
                raise ValueError(f"{name} must be a positive byte count")

    def apply(self, db: sqlite3.Connection):
        page = int(db.execute("PRAGMA page_size").fetchone()[0])
        if self.database_bytes is not None:
            pages = self.database_bytes // page
            if (
                not pages
                or db.execute(f"PRAGMA max_page_count={min(pages, 4294967294)}").fetchone()[0]
                > pages
            ):
                raise CapacityError("database already exceeds the configured page limit")
        if self.cache_bytes is not None:
            if self.cache_bytes < page:
                raise ValueError("cache_bytes must allow at least one SQLite page")
            db.execute(f"PRAGMA cache_size={min(self.cache_bytes // page, 2147483647)}")
            db.execute("PRAGMA mmap_size=0")


class MaintenanceWorker:
    """Each tick owns its connection and write transaction. No backlog of jobs."""

    def __init__(self, connect, interval_s, batch_size):
        interval = finite(interval_s, "interval_s")
        if not 0 < interval <= threading.TIMEOUT_MAX:
            raise ValueError("invalid maintenance interval")
        if type(batch_size) is not int or batch_size < 1:
            raise ValueError("batch_size must be positive")
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error = None
        self.passes = 0

        def run():
            try:
                with connect() as worker:
                    self._ready.set()
                    while not self._stop.wait(interval):
                        worker.maintain(max_rows=batch_size)
                        self.passes += 1
            except Exception as exc:  # noqa: BLE001 - propagate every worker failure to the owner
                self._error = exc
            finally:
                self._ready.set()

        self._thread = threading.Thread(target=run, name="riemanndb-maintenance", daemon=True)
        self._thread.start()
        self._ready.wait()
        self.check()

    @property
    def failed(self) -> bool:
        return self._error is not None

    def check(self):
        if self._error:
            raise RuntimeError("background maintenance failed") from self._error

    def stop(self):
        self._stop.set()
        self._thread.join()
        self.check()
