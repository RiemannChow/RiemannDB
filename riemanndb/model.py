"""Public value objects and time-dependent retention policy."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

DAY = 86400
Point = tuple[float, float, float]


def finite(value: float, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (float, int))
        or not math.isfinite(value)
    ):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def unit(value: float, name: str) -> float:
    value = finite(value, name)
    if not 0 <= value <= 1:
        raise ValueError(f"{name} must be in [0, 1]")
    return value


@dataclass(frozen=True)
class Policy:
    """Persisted per database. Times in seconds, capacity in logical bytes."""

    budget_bytes: int = 64 * 1024 * 1024
    half_life_s: float = 30 * DAY
    cold_after_s: float = 7 * DAY
    forget_below: float = 0.02
    retry_window_s: float = 30 * DAY

    warm_after_s: float | None = None
    archive_after_s: float | None = None

    def __post_init__(self):
        if self.warm_after_s is not None and not 0 <= finite(
            self.warm_after_s, "warm_after_s"
        ) <= finite(self.cold_after_s, "cold_after_s"):
            raise ValueError("warm_after_s must be between zero and cold_after_s")
        if self.archive_after_s is not None and finite(
            self.archive_after_s, "archive_after_s"
        ) < finite(self.cold_after_s, "cold_after_s"):
            raise ValueError("archive_after_s cannot precede cold_after_s")
        if type(self.budget_bytes) is not int or self.budget_bytes <= 0:
            raise ValueError("budget_bytes must be a positive integer")
        if finite(self.half_life_s, "half_life_s") <= 0:
            raise ValueError("half_life_s must be positive")
        if finite(self.retry_window_s, "retry_window_s") < 0:
            raise ValueError("retry_window_s cannot be negative")
        if finite(self.cold_after_s, "cold_after_s") < 0:
            raise ValueError("cold_after_s cannot be negative")
        if not 0 <= finite(self.forget_below, "forget_below") < 0.1:
            raise ValueError("forget_below must be in [0, 0.1)")

    def expiry(self, base: float, touched: float, pinned: bool) -> float | None:
        if pinned or not self.forget_below:
            return None
        return touched + self.half_life_s * math.log2(base / self.forget_below)

    def strength(self, base: float, touched: float, now: float) -> float:
        return base * 2 ** (-max(0, now - touched) / self.half_life_s)


def priority(importance: float, confidence: float, hits: int) -> float:
    """Every recall reinforces the trace, with a bounded logarithmic bonus."""
    return min(1.0, 0.10 + 0.55 * importance + 0.20 * confidence + 0.05 * math.log2(1 + hits))


@dataclass(frozen=True)
class Memory:
    """Search snapshot, before optional reinforcement. Media is loaded separately."""

    id: int
    text: str
    modality: str
    observed_at: float
    position: Point | None
    frame: str
    episode: str | None
    metadata: dict[str, Any]
    fact: str | None
    current: bool
    confidence: float
    importance: float
    pinned: bool
    hits: int
    strength: float
    score: float
    similarity: float | None
    space: str | None
    cold: bool
    size_bytes: int
    tier: str = "hot"
    source: str | None = None
