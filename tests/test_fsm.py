"""Tests for formal TrackState and SessionState FSMs."""

import pytest

from echo_crate.fsm import (
    InvalidStateTransitionError,
    SessionState,
    SyncSession,
    TrackRecord,
    TrackState,
    sanitize_log_text,
)


def test_valid_track_lifecycle() -> None:
    rec = TrackRecord("Artist - Track")
    assert rec.state == TrackState.PENDING

    rec.transition(TrackState.SEARCHING)
    rec.transition(TrackState.MATCHED, video_id="vid123")
    rec.transition(TrackState.ADDED)

    assert rec.state == TrackState.ADDED
    assert rec.video_id == "vid123"
    assert rec.error is None


def test_invalid_track_transitions_raise() -> None:
    rec = TrackRecord("Artist - Track")
    with pytest.raises(InvalidStateTransitionError):
        rec.transition(TrackState.ADDED)

    rec.transition(TrackState.SEARCHING)
    rec.transition(TrackState.MATCHED, video_id="vid123")
    rec.transition(TrackState.ADDED)

    with pytest.raises(InvalidStateTransitionError):
        rec.transition(TrackState.SEARCHING)


def test_searching_state_recovers_to_pending_on_reload() -> None:
    rec = TrackRecord.from_dict("Interrupted Track", {"state": "SEARCHING"})
    assert rec.state == TrackState.PENDING


def test_session_fsm_transitions() -> None:
    session = SyncSession()
    session.transition(SessionState.CATALOG_LOADED)
    session.transition(SessionState.AUTHENTICATING)
    session.transition(SessionState.PLAYLIST_READY)
    session.transition(SessionState.RUNNING)
    session.transition(SessionState.FLUSHING)
    session.transition(SessionState.COMPLETED)

    with pytest.raises(InvalidStateTransitionError):
        session.transition(SessionState.RUNNING)


def test_sanitize_log_text_redacts_secrets() -> None:
    raw = (
        "Request failed with Cookie: __Secure-3PAPISID=secret_tok; SAPISID=xyz "
        "and Authorization: SAPISIDHASH 12345_abcdef"
    )
    cleaned = sanitize_log_text(raw)
    assert "secret_tok" not in cleaned
    assert "12345_abcdef" not in cleaned
    assert "xyz" not in cleaned
    assert "[REDACTED]" in cleaned
