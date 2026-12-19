"""RiemannDB — local, multimodal memory for embodied agents."""

from .database import MemoryDB
from .events import EventConflictError, EventGoneError
from .intelligence import Candidate, Evidence, Recall
from .model import Memory, Policy
from .recovery import IntegrityError
from .resources import ResourceLimits
from .retention import CapacityError
from .security import EncryptionError
from .sync import SyncResult

__all__ = [
    "Candidate",
    "CapacityError",
    "EncryptionError",
    "EventConflictError",
    "EventGoneError",
    "Evidence",
    "IntegrityError",
    "Memory",
    "MemoryDB",
    "Policy",
    "Recall",
    "ResourceLimits",
    "SyncResult",
]
__version__ = "0.8.0"
