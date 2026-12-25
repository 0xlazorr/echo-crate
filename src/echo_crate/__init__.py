"""echo-crate: Resumable local music catalog to YouTube Music playlist importer."""

from echo_crate.fsm import (
    InvalidStateTransitionError,
    SessionState,
    SyncSession,
    TrackRecord,
    TrackState,
)
from echo_crate.parser import (
    ExtractionReport,
    clean_title,
    extract_catalog_to_file,
    is_junk,
    parse_catalog,
)

__version__ = "0.1.0"

__all__ = [
    "ExtractionReport",
    "InvalidStateTransitionError",
    "SessionState",
    "SyncSession",
    "TrackRecord",
    "TrackState",
    "__version__",
    "clean_title",
    "extract_catalog_to_file",
    "is_junk",
    "parse_catalog",
]
