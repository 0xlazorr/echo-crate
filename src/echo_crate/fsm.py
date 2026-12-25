"""Formal, typed Finite State Machines for track and session lifecycles."""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field
from typing import Any

SENSITIVE_HEADER_RE = re.compile(
    r"(?:SAPISIDHASH\s+\S+|__Secure-[A-Za-z0-9_-]+=[^;\s]+|SAPISID=[^;\s]+|"
    r"SID=[^;\s]+|HSID=[^;\s]+|SSID=[^;\s]+|APISID=[^;\s]+|"
    r"Authorization:\s*\S+(?:\s+\S+)?|Cookie:\s*[^\n]+)",
    re.IGNORECASE,
)


def sanitize_log_text(text: str) -> str:
    """Redact cookies, session tokens, and auth headers from logs and checkpoints."""
    return SENSITIVE_HEADER_RE.sub("[REDACTED]", str(text))


class InvalidStateTransitionError(RuntimeError):
    """Raised when an undeclared FSM transition is attempted."""


class TrackState(str, enum.Enum):
    """Explicit lifecycle states for a single track."""

    PENDING = "PENDING"
    SEARCHING = "SEARCHING"
    MATCHED = "MATCHED"
    ADDED = "ADDED"
    DUPLICATE_SKIPPED = "DUPLICATE_SKIPPED"
    UNMATCHED = "UNMATCHED"
    FAILED = "FAILED"


TRACK_TRANSITIONS: dict[TrackState, frozenset[TrackState]] = {
    TrackState.PENDING: frozenset({TrackState.SEARCHING}),
    TrackState.FAILED: frozenset({TrackState.SEARCHING, TrackState.MATCHED}),
    TrackState.SEARCHING: frozenset(
        {
            TrackState.MATCHED,
            TrackState.DUPLICATE_SKIPPED,
            TrackState.UNMATCHED,
            TrackState.FAILED,
        }
    ),
    TrackState.MATCHED: frozenset(
        {
            TrackState.ADDED,
            TrackState.DUPLICATE_SKIPPED,
            TrackState.FAILED,
        }
    ),
    TrackState.ADDED: frozenset(),
    TrackState.DUPLICATE_SKIPPED: frozenset(),
    TrackState.UNMATCHED: frozenset({TrackState.SEARCHING}),
}


class SessionState(str, enum.Enum):
    """Explicit lifecycle states for a sync session."""

    INIT = "INIT"
    CATALOG_LOADED = "CATALOG_LOADED"
    AUTHENTICATING = "AUTHENTICATING"
    PLAYLIST_READY = "PLAYLIST_READY"
    RUNNING = "RUNNING"
    FLUSHING = "FLUSHING"
    INTERRUPTED = "INTERRUPTED"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"


SESSION_TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    SessionState.INIT: frozenset({SessionState.CATALOG_LOADED, SessionState.ABORTED}),
    SessionState.CATALOG_LOADED: frozenset(
        {
            SessionState.AUTHENTICATING,
            SessionState.RUNNING,
            SessionState.COMPLETED,
            SessionState.ABORTED,
        }
    ),
    SessionState.AUTHENTICATING: frozenset(
        {SessionState.PLAYLIST_READY, SessionState.ABORTED}
    ),
    SessionState.PLAYLIST_READY: frozenset(
        {
            SessionState.RUNNING,
            SessionState.FLUSHING,
            SessionState.INTERRUPTED,
            SessionState.COMPLETED,
            SessionState.ABORTED,
        }
    ),
    SessionState.RUNNING: frozenset(
        {
            SessionState.FLUSHING,
            SessionState.INTERRUPTED,
            SessionState.COMPLETED,
            SessionState.ABORTED,
        }
    ),
    SessionState.FLUSHING: frozenset(
        {
            SessionState.RUNNING,
            SessionState.COMPLETED,
            SessionState.INTERRUPTED,
            SessionState.ABORTED,
        }
    ),
    SessionState.INTERRUPTED: frozenset({SessionState.COMPLETED, SessionState.ABORTED}),
    SessionState.COMPLETED: frozenset(),
    SessionState.ABORTED: frozenset(),
}


@dataclass
class TrackRecord:
    """State record for one normalized catalog entry."""

    title: str
    state: TrackState = TrackState.PENDING
    video_id: str | None = None
    error: str | None = None

    def transition(
        self,
        new_state: TrackState,
        *,
        video_id: str | None = None,
        error: str | None = None,
    ) -> None:
        allowed = TRACK_TRANSITIONS[self.state]
        if new_state not in allowed:
            raise InvalidStateTransitionError(
                f"Invalid TrackState transition for '{self.title}': "
                f"{self.state.value} -> {new_state.value}"
            )
        self.state = new_state
        if video_id is not None:
            self.video_id = video_id
        self.error = sanitize_log_text(error) if error else None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"state": self.state.value}
        if self.video_id is not None:
            payload["video_id"] = self.video_id
        if self.error is not None:
            payload["error"] = self.error
        return payload

    @classmethod
    def from_dict(cls, title: str, data: dict[str, Any]) -> TrackRecord:
        raw_state = data.get("state", TrackState.PENDING.value)
        state = TrackState(raw_state)
        if state == TrackState.SEARCHING:
            state = TrackState.PENDING
        return cls(
            title=title,
            state=state,
            video_id=data.get("video_id"),
            error=data.get("error"),
        )


@dataclass
class SyncSession:
    """Formal session FSM holding playlist identity and track states."""

    state: SessionState = SessionState.INIT
    playlist_id: str | None = None
    tracks: dict[str, TrackRecord] = field(default_factory=dict)
    playlist_video_ids: set[str] = field(default_factory=set)

    def transition(self, new_state: SessionState) -> None:
        allowed = SESSION_TRANSITIONS[self.state]
        if new_state not in allowed:
            raise InvalidStateTransitionError(
                f"Invalid SessionState transition: {self.state.value} -> {new_state.value}"
            )
        self.state = new_state

    def counts(self) -> dict[TrackState, int]:
        totals = {state: 0 for state in TrackState}
        for rec in self.tracks.values():
            totals[rec.state] += 1
        return totals
