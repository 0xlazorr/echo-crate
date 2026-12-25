"""Atomic checkpoint storage and strict credential file validation."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path

from echo_crate.fsm import SyncSession, TrackRecord, TrackState

CHECKPOINT_SCHEMA_VERSION = 2


def enforce_auth_file_permissions(auth_path: Path) -> bool:
    """Restrict auth JSON file permissions to owner-only (0600). Returns True if modified."""
    if not auth_path.exists():
        return False
    mode = stat.S_IMODE(auth_path.stat().st_mode)
    if mode & 0o077:
        os.chmod(auth_path, 0o600)
        return True
    return False


def validate_auth_file(auth_path: Path) -> None:
    """Validate auth JSON structure and tighten filesystem permissions."""
    if not auth_path.exists():
        raise FileNotFoundError(
            f"Missing {auth_path}. Run 'ytmusicapi browser' or 'ytmusicapi oauth' to create it."
        )
    enforce_auth_file_permissions(auth_path)
    try:
        with auth_path.open("r", encoding="utf-8") as f:
            raw = json.load(f)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{auth_path.name} is not valid JSON.") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{auth_path.name} must contain a JSON object.")

    lower_keys = {k.lower() for k in raw}
    is_oauth = {"access_token", "refresh_token"}.issubset(lower_keys)
    is_browser = {"cookie", "x-goog-authuser"}.issubset(lower_keys)
    if not (is_oauth or is_browser):
        raise ValueError(
            f"{auth_path.name} is missing required credentials "
            "(expected browser headers 'cookie' + 'x-goog-authuser' or OAuth tokens)."
        )


def load_progress(progress_path: Path, songs: list[str]) -> SyncSession:
    """Load checkpoint into a SyncSession, preserving track ordering and recovering crashed runs."""
    session = SyncSession()
    for song in songs:
        session.tracks[song] = TrackRecord(title=song)

    if not progress_path.exists():
        return session

    with progress_path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    session.playlist_id = data.get("playlist_id")

    if data.get("schema_version") == CHECKPOINT_SCHEMA_VERSION and isinstance(
        data.get("tracks"), dict
    ):
        for title, entry in data["tracks"].items():
            record = TrackRecord.from_dict(title, entry)
            session.tracks[title] = record
            if record.state == TrackState.ADDED and record.video_id:
                session.playlist_video_ids.add(record.video_id)
        for vid in data.get("playlist_video_ids", []):
            if isinstance(vid, str):
                session.playlist_video_ids.add(vid)
    elif isinstance(data.get("processed"), dict):
        for title, video_id in data["processed"].items():
            if video_id:
                session.tracks[title] = TrackRecord(
                    title=title, state=TrackState.ADDED, video_id=video_id
                )
                session.playlist_video_ids.add(video_id)
            else:
                session.tracks[title] = TrackRecord(title=title, state=TrackState.UNMATCHED)

    return session


def save_progress(progress_path: Path, session: SyncSession) -> None:
    """Atomically write checkpoint JSON with 0600 permissions via temp file + fsync + replace."""
    payload = {
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "playlist_id": session.playlist_id,
        "playlist_video_ids": sorted(session.playlist_video_ids),
        "tracks": {title: rec.to_dict() for title, rec in session.tracks.items()},
    }
    progress_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".progress_", suffix=".tmp", dir=progress_path.parent)
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, progress_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def write_unmatched(unmatched_path: Path, session: SyncSession) -> int:
    """Write all UNMATCHED tracks to a newline-delimited review file."""
    unmatched = [
        title for title, rec in session.tracks.items() if rec.state == TrackState.UNMATCHED
    ]
    with unmatched_path.open("w", encoding="utf-8") as f:
        for item in unmatched:
            f.write(item + "\n")
    return len(unmatched)
