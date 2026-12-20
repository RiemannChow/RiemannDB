"""RiemannDB — local, multimodal memory for embodied agents."""

from .database import MemoryDB
from .events import EventConflictError, EventGoneError
from .intelligence import Candidate, Evidence, Recall
from .model import Memory, Policy
from .recovery import IntegrityError
from .resources import ResourceLimits
from .retention import CapacityError
from .schema import VERSION as FORMAT_VERSION
from .security import EncryptionError
from .sync import SyncResult
from .transfer import FrameStore

__all__ = [
    "FORMAT_VERSION",
    "Candidate",
    "CapacityError",
    "EncryptionError",
    "EventConflictError",
    "EventGoneError",
    "Evidence",
    "FrameStore",
    "IntegrityError",
    "Memory",
    "MemoryDB",
    "Policy",
    "Recall",
    "ResourceLimits",
    "SyncResult",
]
__version__ = "1.4.0"
