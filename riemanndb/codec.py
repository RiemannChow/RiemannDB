"""Index text and encode embeddings without model or numerical dependencies."""

from __future__ import annotations

import hashlib
import math
import re
import struct
import unicodedata
from collections.abc import Iterable

# unicode61 otherwise treats a whole run of Han characters as a single word.
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af]")


def tokens(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return _HAN.sub(r" \g<0> ", text)


def phrase(text: str) -> str:
    """Treat user input as a literal token phrase, never an FTS expression."""
    return '"' + tokens(text).replace('"', '""') + '"'


def normalize(vector: Iterable[float]) -> tuple[float, ...]:
    if isinstance(vector, (str, bytes)):
        raise TypeError("expected an iterable of numbers")
    values = tuple(float(v) for v in vector)
    if not 1 <= len(values) <= 16384:
        raise ValueError("embedding must have 1 to 16384 dimensions")
    length = math.hypot(*values)
    if not length or not math.isfinite(length):
        raise ValueError("embedding must have finite, nonzero norm")
    return tuple(v / length for v in values)


def pack(vector: tuple[float, ...]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def content_digest(metadata: str, vector: bytes | None) -> bytes:
    encoded = metadata.encode()
    digest = hashlib.sha256(struct.pack("<Q", len(encoded)))
    digest.update(encoded)
    digest.update(vector or b"")
    return digest.digest()


def quantize(blob: bytes) -> bytes:
    values = struct.unpack(f"<{len(blob) // 4}f", blob)
    peak = max(map(abs, values))
    # A positive per-vector scale cancels when computing cosine similarity.
    return struct.pack(f"{len(values)}b", *(round(127 * x / peak) for x in values))


def cosine(query: tuple[float, ...], blob: bytes, cold: bool) -> float:
    values = struct.unpack(f"{len(query)}b" if cold else f"<{len(query)}f", blob)
    score = math.fsum(a * b for a, b in zip(query, values)) / math.hypot(*values)
    return max(-1.0, min(1.0, score))
