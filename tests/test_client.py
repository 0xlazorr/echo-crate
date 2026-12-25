"""Tests for duplicate filtering, remote sync, and recursive batch bisection."""

from pathlib import Path
from typing import Any

from echo_crate.client import flush_matched_tracks
from echo_crate.fsm import SyncSession, TrackRecord, TrackState


class FakeYTMusic:
    def __init__(self, existing: list[str], bad_ids: set[str]) -> None:
        self.playlist = list(existing)
        self.bad_ids = set(bad_ids)
        self.calls: list[list[str]] = []

    def add_playlist_items(
        self,
        playlist_id: str,
        video_ids: list[str],
        duplicates: bool = False,
    ) -> dict[str, Any]:
        self.calls.append(list(video_ids))
        if any(vid in self.bad_ids for vid in video_ids):
            return {"status": "STATUS_FAILED"}
        if not duplicates and (
            len(set(video_ids)) != len(video_ids)
            or any(vid in self.playlist for vid in video_ids)
        ):
            return {"status": "STATUS_FAILED"}
        self.playlist.extend(video_ids)
        return {"status": "STATUS_SUCCEEDED", "playlistEditResults": []}


def test_flush_deduplicates_and_bisects_single_bad_video(tmp_path: Path) -> None:
    prog = tmp_path / "progress.json"
    yt = FakeYTMusic(existing=["vid_remote"], bad_ids={"vid_bad"})
    session = SyncSession(playlist_id="PL_TEST", playlist_video_ids={"vid_remote"})

    records = [
        TrackRecord("Track 1", TrackState.MATCHED, "vid_ok_1"),
        TrackRecord("Track 2", TrackState.MATCHED, "vid_bad"),
        TrackRecord("Track 3", TrackState.MATCHED, "vid_ok_2"),
        TrackRecord("Track 4", TrackState.MATCHED, "vid_ok_1"),
        TrackRecord("Track 5", TrackState.MATCHED, "vid_remote"),
    ]
    for rec in records:
        session.tracks[rec.title] = rec

    added, dups, failed = flush_matched_tracks(
        yt,
        session,
        records,
        prog,
        batch_delay=0.0,
        max_retries=1,
    )

    assert (added, dups, failed) == (2, 2, 1)
    assert session.tracks["Track 1"].state == TrackState.ADDED
    assert session.tracks["Track 2"].state == TrackState.FAILED
    assert session.tracks["Track 3"].state == TrackState.ADDED
    assert session.tracks["Track 4"].state == TrackState.DUPLICATE_SKIPPED
    assert session.tracks["Track 5"].state == TrackState.DUPLICATE_SKIPPED
    assert sorted(yt.playlist) == ["vid_ok_1", "vid_ok_2", "vid_remote"]
