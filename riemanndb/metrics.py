"""Connection-local operation metrics and read-only storage gauges."""

from __future__ import annotations

import time
from bisect import bisect_left
from dataclasses import dataclass, field
from functools import wraps
from itertools import accumulate

from .retention import TIERS

# The final overflow bucket is implicit. Operation names are SDK constants.
_BOUNDS = (0.0001, 0.0005, 0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5)


@dataclass
class Timing:
    elapsed: float = 0
    failures: int = 0
    counts: list[int] = field(default_factory=lambda: [0] * (len(_BOUNDS) + 1))

    def snapshot(self):
        names = [str(b) for b in _BOUNDS] + ["+Inf"]
        return {
            "count": sum(self.counts),
            "errors": self.failures,
            "seconds": self.elapsed,
            "buckets": dict(zip(names, accumulate(self.counts))),
        }


def measured(operation):
    """Include validation, lock waits and commit time, without storing arguments."""

    @wraps(operation)
    def record(self, *args, **kwargs):
        sample = self._timings.get(operation.__name__)
        if sample is None:
            sample = self._timings[operation.__name__] = Timing()
        start = time.perf_counter()
        try:
            return operation(self, *args, **kwargs)
        except BaseException:
            sample.failures += 1
            raise
        finally:
            duration = time.perf_counter() - start
            sample.elapsed += duration
            sample.counts[bisect_left(_BOUNDS, duration)] += 1

    return record


def page_metrics(values, page, budget):
    limit = min(budget // page, 4294967294) * page
    if limit < page:
        raise ValueError("database_bytes must allow at least one page")
    occupied = values["page_bytes"] - values["freelist_bytes"]
    values.update(
        page_limit_bytes=limit,
        page_headroom_bytes=max(0, limit - occupied),
        page_limit_ratio=occupied / limit,
    )


def gauges(db, now, budget=None):
    page = int(db.execute("PRAGMA page_size").fetchone()[0])
    values = {
        "page_bytes": page * db.execute("PRAGMA page_count").fetchone()[0],
        "freelist_bytes": page * db.execute("PRAGMA freelist_count").fetchone()[0],
        "expired_records": db.execute(
            "SELECT count(*) FROM memories WHERE expires<=?", (now,)
        ).fetchone()[0],
        "retired_events": db.execute("SELECT count(*) FROM retired").fetchone()[0],
        "sync_peers": db.execute("SELECT count(*) FROM sync_progress").fetchone()[0],
        "published_records": db.execute(
            "SELECT count(*) FROM outbox WHERE removed=0"
        ).fetchone()[0],
        "withdrawal_markers": db.execute(
            "SELECT count(*) FROM outbox WHERE removed=1"
        ).fetchone()[0],
        "imported_records": db.execute("SELECT count(*) FROM origins").fetchone()[0],
    }
    if budget is not None:
        page_metrics(values, page, budget)
    tiers = dict.fromkeys(TIERS, 0)
    for stage, count in db.execute("SELECT stage,count(*) FROM memories GROUP BY stage"):
        tiers[TIERS[stage]] = count
    values.update({f"{name}_records": count for name, count in tiers.items()})
    return values


def prometheus(snapshot):
    lines = []
    for label, value in sorted(snapshot["gauges"].items()):
        name = "riemanndb_" + label
        lines.extend([f"# TYPE {name} gauge", f"{name} {value}"])
    operations = sorted(snapshot["operations"].items())
    if operations:
        name = "riemanndb_operation_seconds"
        lines.append(f"# TYPE {name} histogram")
        for op, t in operations:
            for le, count in t["buckets"].items():
                lines.append(f'{name}_bucket{{operation="{op}",le="{le}"}} {count}')
            lines.append(f'{name}_sum{{operation="{op}"}} {t["seconds"]}')
            lines.append(f'{name}_count{{operation="{op}"}} {t["count"]}')
        lines.append("# TYPE riemanndb_operation_errors_total counter")
        for op, t in operations:
            lines.append(f'riemanndb_operation_errors_total{{operation="{op}"}} {t["errors"]}')
    return "\n".join(lines) + "\n"
