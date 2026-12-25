"""Tests for atomic checkpoint persistence and auth file hardening."""

import json
import os
import stat
from pathlib import Path

import pytest

from echo_crate.fsm import SyncSession, TrackRecord, TrackState
from echo_crate.store import load_progress, save_progress, validate_auth_file, write_unmatched


def test_validate_auth_file_hardens_permissions(tmp_path: Path) -> None:
    auth = tmp_path / "browser.json"
    auth.write_text(json.dumps({"cookie": "a=b", "x-goog-authuser": "0"}), encoding="utf-8")
    os.chmod(auth, 0o644)

    validate_auth_file(auth)
    assert stat.S_IMODE(auth.stat().st_mode) == 0o600


def test_validate_auth_file_accepts_oauth_and_rejects_incomplete(tmp_path: Path) -> None:
    oauth = tmp_path / "oauth.json"
    oauth.write_text(json.dumps({"access_token": "tok", "refresh_token": "ref"}), encoding="utf-8")
    validate_auth_file(oauth)

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"user-agent": "firefox"}), encoding="utf-8")
    with pytest.raises(ValueError, match="missing required credentials"):
        validate_auth_file(bad)


def test_save_and_reload_checkpoint_atomic_permissions(tmp_path: Path) -> None:
    prog = tmp_path / "progress.json"
    session = SyncSession(playlist_id="PL_123", playlist_video_ids={"vid1"})
    session.tracks["Track A"] = TrackRecord("Track A", TrackState.ADDED, "vid1")
    session.tracks["Track B"] = TrackRecord("Track B", TrackState.UNMATCHED)
    session.tracks["Track C"] = TrackRecord("Track C", TrackState.MATCHED, "vid2")

    save_progress(prog, session)
    assert stat.S_IMODE(prog.stat().st_mode) == 0o600

    reloaded = load_progress(prog, ["Track A", "Track B", "Track C", "Track D"])
    assert reloaded.playlist_id == "PL_123"
    assert reloaded.tracks["Track A"].state == TrackState.ADDED
    assert reloaded.tracks["Track B"].state == TrackState.UNMATCHED
    assert reloaded.tracks["Track C"].state == TrackState.MATCHED
    assert reloaded.tracks["Track D"].state == TrackState.PENDING

    unmatched_file = tmp_path / "unmatched.txt"
    count = write_unmatched(unmatched_file, reloaded)
    assert count == 1
    assert unmatched_file.read_text(encoding="utf-8").strip() == "Track B"
