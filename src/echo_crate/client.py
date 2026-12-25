"""YouTube Music search with relevance scoring, remote deduplication, and bisected writes."""

from __future__ import annotations

import random
import re
import time
from pathlib import Path
from typing import Any

from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicError, YTMusicServerError, YTMusicUserError

from echo_crate.fsm import SyncSession, TrackRecord, TrackState, sanitize_log_text
from echo_crate.store import save_progress

DEFAULT_MAX_RETRIES = 3
DEFAULT_BATCH_DELAY = 1.5
MIN_MATCH_SCORE = 0.25

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
_STOP_WORDS = {"ft", "feat", "featuring", "the", "and", "official", "video", "audio", "remix"}


def _tokenize(text: str) -> set[str]:
    return {tok for tok in _TOKEN_RE.findall(text.lower()) if tok not in _STOP_WORDS}


def score_search_candidate(query: str, item: dict[str, Any]) -> float:
    """
    Score a YouTube Music search candidate against the query using token overlap across
    candidate title + artist names. Prevents blind fallback to unrelated recommended tracks.
    """
    title = str(item.get("title") or "")
    artists = " ".join(
        str(a.get("name") or "") for a in (item.get("artists") or []) if isinstance(a, dict)
    )
    q_tokens = _tokenize(query)
    c_tokens = _tokenize(f"{title} {artists}")
    if not q_tokens:
        return 1.0 if title else 0.0
    if not c_tokens:
        return 0.0

    overlap = len(q_tokens & c_tokens) / len(q_tokens)
    # Small bonus if exact song title tokens are covered cleanly
    title_tokens = _tokenize(title)
    title_overlap = len(q_tokens & title_tokens) / max(1, len(title_tokens)) if title_tokens else 0.0
    return (0.75 * overlap) + (0.25 * title_overlap)


def is_auth_error(exc: Exception) -> bool:
    """Detect expired or rejected YouTube Music session errors."""
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "401",
            "403",
            "unauthorized",
            "unauthenticated",
            "sign in",
            "login",
            "please provide authentication",
            "invalid credentials",
        )
    )


def _sleep_backoff(attempt: int) -> None:
    base = min(30.0, 2.0 ** attempt)
    jitter = random.uniform(0.2, 1.0)
    time.sleep(base + jitter)


def find_track(
    yt_search: YTMusic,
    query: str,
    *,
    max_retries: int = DEFAULT_MAX_RETRIES,
    min_score: float = MIN_MATCH_SCORE,
) -> str | None:
    """
    Resolve a cleaned query to the best-matching YouTube Music videoId.

    Important: Pass an unauthenticated `YTMusic()` client for searching. Authenticated
    search endpoints on free/regional accounts can return null videoIds for top song
    matches or reorder results with personalized recommendations.
    """
    best_vid: str | None = None
    best_score = -1.0

    for search_filter in ("songs", "videos"):
        for attempt in range(max_retries):
            try:
                results = yt_search.search(query, filter=search_filter, limit=5) or []
                for rank, item in enumerate(results):
                    vid = item.get("videoId")
                    if not isinstance(vid, str) or not vid:
                        continue
                    score = score_search_candidate(query, item)
                    # Slight tie-breaker favoring songs over videos and higher search rank
                    adjusted = score + (0.05 if search_filter == "songs" else 0.0) - (rank * 0.01)
                    if adjusted > best_score:
                        best_score = adjusted
                        best_vid = vid
                if best_vid is not None and best_score >= 0.65:
                    return best_vid
                break
            except Exception as exc:
                if is_auth_error(exc):
                    raise
                if attempt + 1 >= max_retries:
                    raise
                _sleep_backoff(attempt)

    if best_vid is not None and best_score >= min_score:
        return best_vid
    return None


def sync_remote_playlist_ids(yt: YTMusic, playlist_id: str) -> set[str]:
    """Fetch existing videoIds from a target playlist to prevent duplicate batch rejections."""
    playlist = yt.get_playlist(playlist_id, limit=None)
    existing: set[str] = set()
    for track in playlist.get("tracks", []):
        vid = track.get("videoId")
        if isinstance(vid, str) and vid:
            existing.add(vid)
    return existing


def _add_batch_succeeded(resp: Any) -> bool:
    return isinstance(resp, dict) and "SUCCEEDED" in str(resp.get("status", ""))


def flush_matched_tracks(
    yt: YTMusic,
    session: SyncSession,
    records: list[TrackRecord],
    progress_path: Path,
    *,
    batch_delay: float = DEFAULT_BATCH_DELAY,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> tuple[int, int, int]:
    """
    Push MATCHED tracks to YouTube Music with duplicate filtering and recursive bisection.
    If a batch is rejected due to a single unavailable or invalid videoId, the batch splits
    until all valid tracks succeed and only the failing track transitions to FAILED.
    Returns (added_count, duplicate_count, failed_count).
    """
    added_count = 0
    dup_count = 0
    failed_count = 0

    deduped: list[TrackRecord] = []
    batch_seen_ids: set[str] = set()

    for rec in records:
        if rec.state != TrackState.MATCHED or not rec.video_id:
            continue
        if rec.video_id in session.playlist_video_ids or rec.video_id in batch_seen_ids:
            rec.transition(TrackState.DUPLICATE_SKIPPED)
            dup_count += 1
            continue
        batch_seen_ids.add(rec.video_id)
        deduped.append(rec)

    if not deduped:
        save_progress(progress_path, session)
        return added_count, dup_count, failed_count

    def _submit(chunk: list[TrackRecord]) -> None:
        nonlocal added_count, failed_count
        video_ids = [r.video_id for r in chunk if r.video_id is not None]
        if not video_ids or not session.playlist_id:
            return

        last_err: str | None = None
        for attempt in range(max_retries):
            try:
                resp = yt.add_playlist_items(
                    session.playlist_id,
                    video_ids,
                    duplicates=False,
                )
                if _add_batch_succeeded(resp):
                    for rec in chunk:
                        rec.transition(TrackState.ADDED)
                        if rec.video_id:
                            session.playlist_video_ids.add(rec.video_id)
                    added_count += len(chunk)
                    return
                last_err = sanitize_log_text(f"Unexpected playlist add response: {resp}")
                break
            except YTMusicUserError as exc:
                last_err = sanitize_log_text(str(exc))
                break
            except (YTMusicServerError, YTMusicError, Exception) as exc:
                if is_auth_error(exc):
                    raise
                last_err = sanitize_log_text(str(exc))
                if attempt + 1 < max_retries:
                    _sleep_backoff(attempt)

        if len(chunk) == 1:
            chunk[0].transition(TrackState.FAILED, error=last_err or "Playlist add rejected")
            failed_count += 1
            print(f"    ! Failed to add '{chunk[0].title}': {chunk[0].error}", flush=True)
            return

        mid = len(chunk) // 2
        print(
            f"    ! Batch of {len(chunk)} failed ({last_err}); "
            f"bisecting into {mid} + {len(chunk) - mid}...",
            flush=True,
        )
        time.sleep(batch_delay)
        _submit(chunk[:mid])
        time.sleep(batch_delay)
        _submit(chunk[mid:])

    _submit(deduped)
    save_progress(progress_path, session)
    return added_count, dup_count, failed_count
