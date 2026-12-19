"""RiemannDB — local, multimodal memory for embodied agents."""

from .database import MemoryDB
from .events import EventConflictError, EventGoneError
from .model import Memory, Policy
from .recovery import IntegrityError
from .retention import CapacityError

__all__ = [
    "CapacityError",
    "EventConflictError",
    "EventGoneError",
    "IntegrityError",
    "Memory",
    "MemoryDB",
    "Policy",
]
__version__ = "0.3.0"
