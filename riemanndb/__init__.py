"""RiemannDB — local, multimodal memory for embodied agents."""

from .database import MemoryDB
from .events import EventConflictError, EventGoneError
from .intelligence import Candidate, Evidence, Recall
from .model import Memory, Policy
from .recovery import IntegrityError
from .resources import ResourceLimits
from .retention import CapacityError

__all__ = [
    "Candidate",
    "CapacityError",
    "EventConflictError",
    "EventGoneError",
    "Evidence",
    "IntegrityError",
    "Memory",
    "MemoryDB",
    "Policy",
    "Recall",
    "ResourceLimits",
]
__version__ = "0.5.0"
