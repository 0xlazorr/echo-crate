"""Command-line interface and guided setup wizard for echo-crate."""

from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path
from typing import Any

from ytmusicapi import YTMusic

from echo_crate.auth import run_browser_auth_setup
from echo_crate.client import (
    DEFAULT_BATCH_DELAY,
    find_track,
    flush_matched_tracks,
    is_auth_error,
    sync_remote_playlist_ids,
)
from echo_crate.fsm import SessionState, SyncSession, TrackRecord, TrackState, sanitize_log_text
from echo_crate.parser import extract_catalog_to_file, parse_catalog
from echo_crate.store import load_progress, save_progress, validate_auth_file, write_unmatched

DEFAULT_INPUT = "songs.txt"
DEFAULT_AUTH = "browser.json"
DEFAULT_PROGRESS = "progress.json"
DEFAULT_UNMATCHED = "unmatched.txt"
DEFAULT_TITLE = "My Music Library"
DEFAULT_DESC = "Imported from local music catalog with echo-crate"
DEFAULT_BATCH_SIZE = 50
DEFAULT_SEARCH_DELAY = 0.5

SUBCOMMANDS = {"wizard", "extract", "auth", "sync"}


def _add_sync_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--input",
        "-i",
        default=DEFAULT_INPUT,
        help=f"Input catalog (.txt, .docx, .csv, .m3u/.m3u8) or audio folder. Default: {DEFAULT_INPUT}",
    )
    parser.add_argument(
        "--auth",
        default=DEFAULT_AUTH,
        help=f"Path to browser.json or oauth.json credential file. Default: {DEFAULT_AUTH}",
    )
    parser.add_argument(
        "--progress",
        default=DEFAULT_PROGRESS,
        help=f"Checkpoint JSON path. Default: {DEFAULT_PROGRESS}",
    )
    parser.add_argument(
        "--unmatched",
        default=DEFAULT_UNMATCHED,
        help=f"Output file for unmatched tracks. Default: {DEFAULT_UNMATCHED}",
    )
    parser.add_argument(
        "--title",
        default=DEFAULT_TITLE,
        help=f"Playlist title when creating a new playlist. Default: '{DEFAULT_TITLE}'",
    )
    parser.add_argument(
        "--description",
        default=DEFAULT_DESC,
        help=f"Playlist description. Default: '{DEFAULT_DESC}'",
    )
    parser.add_argument(
        "--privacy",
        choices=("PRIVATE", "UNLISTED", "PUBLIC"),
        default="PRIVATE",
        help="Privacy setting for newly created playlists. Default: PRIVATE",
    )
    parser.add_argument(
        "--playlist-id",
        default=None,
        help="Existing YouTube Music playlist ID to append into instead of creating a new one.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Tracks per playlist write batch. Default: {DEFAULT_BATCH_SIZE}",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_SEARCH_DELAY,
        help=f"Seconds between search requests. Default: {DEFAULT_SEARCH_DELAY}",
    )
    parser.add_argument(
        "--preview",
        type=int,
        metavar="N",
        default=None,
        help="Parse and display the first N cleaned tracks without calling YouTube Music.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate catalog, checkpoint, and auth file without making network requests.",
    )
    parser.add_argument(
        "--search-only",
        action="store_true",
        help="Resolve tracks to YouTube Music video IDs anonymously into progress.json without auth.",
    )
    parser.add_argument(
        "--retry-unmatched",
        action="store_true",
        help="Re-search tracks previously marked UNMATCHED.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process at most N pending tracks in this run.",
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="echo-crate",
        description=(
            "Turn local music folders or song lists into YouTube Music playlists. "
            "Run 'echo-crate' with no arguments to launch the interactive step-by-step wizard."
        ),
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser(
        "wizard",
        help="Launch the guided interactive setup (scan songs -> sign in -> sync playlist).",
    )

    extract_parser = sub.add_parser(
        "extract",
        help="Scan music folders, audio files, zip archives, or exports into a clean songs.txt (or .csv).",
    )
    extract_parser.add_argument(
        "sources",
        nargs="+",
        help="One or more music folders, audio files, .zip archives, or export files (.xml, .docx, .csv, .m3u/.m3u8, .txt).",
    )
    extract_parser.add_argument(
        "--output",
        "-o",
        default=DEFAULT_INPUT,
        help=f"Output song list path (.txt or .csv). Default: {DEFAULT_INPUT}",
    )
    extract_parser.add_argument(
        "--filename-only",
        action="store_true",
        help="Skip embedded audio metadata tags (ID3/MP4/FLAC) and extract from filenames only.",
    )
    extract_parser.add_argument(
        "--raw",
        action="store_true",
        help="Keep raw track names without stripping site tags or track numbers.",
    )
    extract_parser.add_argument(
        "--preview",
        type=int,
        metavar="N",
        default=10,
        help="Show the first N extracted tracks after writing (0 to hide). Default: 10",
    )

    auth_parser = sub.add_parser(
        "auth",
        help="Walk through copying YouTube Music headers to create browser.json.",
    )
    auth_parser.add_argument(
        "--output",
        "-o",
        default=DEFAULT_AUTH,
        help=f"Where to save credentials. Default: {DEFAULT_AUTH}",
    )
    auth_parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip live playlist connection test after saving credentials.",
    )

    sync_parser = sub.add_parser(
        "sync",
        help="Match tracks on YouTube Music and add them to a playlist.",
    )
    _add_sync_arguments(sync_parser)

    return parser


def print_summary(session: SyncSession) -> None:
    counts = session.counts()
    print(
        "\nSummary: "
        f"ADDED={counts[TrackState.ADDED]} | "
        f"DUPLICATE_SKIPPED={counts[TrackState.DUPLICATE_SKIPPED]} | "
        f"MATCHED_PENDING={counts[TrackState.MATCHED]} | "
        f"UNMATCHED={counts[TrackState.UNMATCHED]} | "
        f"FAILED={counts[TrackState.FAILED]} | "
        f"PENDING={counts[TrackState.PENDING]}",
        flush=True,
    )


def run_extract(args: argparse.Namespace) -> int:
    sources = [Path(s).expanduser() for s in args.sources]
    missing = [str(s) for s in sources if not s.exists()]
    if missing:
        print(f"Source not found: {', '.join(missing)}", file=sys.stderr)
        return 1

    report = extract_catalog_to_file(
        sources,
        args.output,
        raw=args.raw,
        prefer_tags=not args.filename_only,
    )
    print(f"Extracted {report.written_count} unique tracks -> {report.output}")
    print(
        f"Stats: raw={report.raw_count} | junk_filtered={report.junk_dropped} | "
        f"duplicates_removed={report.duplicates_removed}"
    )
    if report.tags_used or report.filenames_used:
        print(
            f"Metadata source: embedded_tags={report.tags_used} | "
            f"filenames={report.filenames_used}"
        )
    if report.formats_found:
        fmt_summary = ", ".join(f"{k}: {v}" for k, v in sorted(report.formats_found.items()))
        print(f"Audio formats found: {fmt_summary}")

    if args.preview > 0 and report.written_count > 0:
        lines = report.output.read_text(encoding="utf-8").splitlines()
        if report.output.suffix.lower() == ".csv" and lines:
            lines = lines[1:]
        print(f"\nPreview (first {min(args.preview, len(lines))}):")
        for idx, title in enumerate(lines[: args.preview], start=1):
            print(f"{idx:4d}. {title}")

    print(f"\nNext step: run 'echo-crate sync --input {report.output}'")
    return 0


def run_auth(args: argparse.Namespace) -> int:
    ok = run_browser_auth_setup(Path(args.output), verify=not args.no_verify)
    return 0 if ok else 1


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{label}{suffix}: ").strip()
    if not value:
        return default
    # Strip surrounding quotes from drag-and-drop terminal paths
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    return value


def run_wizard() -> int:
    print("=== echo-crate Guided Setup ===")
    print("This wizard extracts your song list, signs into YouTube Music, and builds your playlist.\n")

    # Step 1: Locate source and build clean songs.txt
    default_music = Path.home() / "Music"
    default_source = (
        DEFAULT_INPUT
        if Path(DEFAULT_INPUT).exists()
        else (str(default_music) if default_music.exists() else DEFAULT_INPUT)
    )
    source_raw = _prompt(
        "Step 1 - Path to your Music folder or song file (.txt, .docx, .csv, .m3u)",
        default_source,
    )
    source_path = Path(source_raw).expanduser()
    if not source_path.exists():
        print(f"Could not find '{source_path}'. Check the path and re-run 'echo-crate'.", file=sys.stderr)
        return 1

    output_songs = Path(DEFAULT_INPUT)
    if source_path.resolve() != output_songs.resolve():
        report = extract_catalog_to_file(source_path, output_songs)
        print(
            f"Saved {report.written_count} clean, unique songs to {output_songs} "
            f"(filtered {report.junk_dropped} junk, {report.duplicates_removed} duplicates)."
        )
    else:
        songs = parse_catalog(output_songs)
        print(f"Loaded {len(songs)} clean, unique songs from {output_songs}.")

    preview_songs = parse_catalog(output_songs)[:5]
    if preview_songs:
        print("Sample tracks:")
        for idx, song in enumerate(preview_songs, start=1):
            print(f"  {idx}. {song}")

    # Step 2: Check or run browser authentication
    auth_path = Path(DEFAULT_AUTH)
    auth_ready = False
    try:
        validate_auth_file(auth_path)
        auth_ready = True
        print(f"\nStep 2 - Found valid credentials in {auth_path}.")
    except Exception:
        print(f"\nStep 2 - YouTube Music credentials ({auth_path}) are needed.")
        if not run_browser_auth_setup(auth_path, verify=True):
            return 1
        auth_ready = True

    if not auth_ready:
        return 1

    # Step 3: Playlist settings
    print("\nStep 3 - Playlist Settings")
    title = _prompt("Playlist name", DEFAULT_TITLE)
    privacy_in = _prompt("Visibility (PRIVATE, UNLISTED, PUBLIC)", "PRIVATE").upper()
    privacy = privacy_in if privacy_in in {"PRIVATE", "UNLISTED", "PUBLIC"} else "PRIVATE"

    confirm = _prompt("Start syncing now? (y/n)", "y").lower()
    if confirm not in {"y", "yes"}:
        print(
            f"Stopped before sync. Your songs are ready in {output_songs}. "
            f"Run: echo-crate sync --input {output_songs} --title \"{title}\" --privacy {privacy}"
        )
        return 0

    sync_parser = argparse.ArgumentParser()
    _add_sync_arguments(sync_parser)
    sync_args = sync_parser.parse_args(
        [
            "--input",
            str(output_songs),
            "--auth",
            str(auth_path),
            "--title",
            title,
            "--privacy",
            privacy,
        ]
    )
    return run_sync(sync_args)


def run_sync(args: argparse.Namespace) -> int:
    input_path = Path(args.input).expanduser()
    auth_path = Path(args.auth).expanduser()
    progress_path = Path(args.progress).expanduser()
    unmatched_path = Path(args.unmatched).expanduser()

    if not input_path.exists():
        print(
            f"Missing input source: {input_path}\n"
            "Tip: run 'echo-crate extract <your-music-folder> -o songs.txt' first, "
            "or run 'echo-crate' with no arguments for the guided wizard.",
            file=sys.stderr,
        )
        return 1

    songs = parse_catalog(input_path)
    session = load_progress(progress_path, songs)
    session.transition(SessionState.CATALOG_LOADED)
    print(f"Parsed {len(songs)} unique, cleaned tracks from {input_path}.", flush=True)

    if args.preview is not None:
        count = max(0, args.preview)
        for i, song in enumerate(songs[:count], start=1):
            print(f"{i:4d}. {song}")
        session.transition(SessionState.COMPLETED)
        return 0

    if args.playlist_id and not session.playlist_id:
        session.playlist_id = args.playlist_id

    if args.dry_run:
        auth_status = "OK"
        try:
            validate_auth_file(auth_path)
        except Exception as exc:
            auth_status = f"NOT READY ({sanitize_log_text(str(exc))})"
        print(f"Dry-run auth check ({auth_path}): {auth_status}")
        print(f"Checkpoint ({progress_path}): playlist_id={session.playlist_id or '(new)'}")
        print_summary(session)
        session.transition(SessionState.COMPLETED)
        return 0

    stop_requested = False

    def _handle_signal(signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        if not stop_requested:
            stop_requested = True
            print(
                f"\nReceived signal {signum}. Finishing current track and checkpointing...",
                flush=True,
            )

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    if args.search_only:
        yt = YTMusic()
        session.transition(SessionState.RUNNING)
        seen_video_ids: set[str] = set(session.playlist_video_ids)
        for rec in session.tracks.values():
            if rec.video_id and rec.state in (TrackState.MATCHED, TrackState.ADDED):
                seen_video_ids.add(rec.video_id)

        total = len(songs)
        processed_this_run = 0
        for idx, song in enumerate(songs, start=1):
            if stop_requested:
                break
            if args.limit is not None and processed_this_run >= args.limit:
                break

            rec = session.tracks[song]
            should_search = rec.state in (TrackState.PENDING, TrackState.FAILED) or (
                args.retry_unmatched and rec.state == TrackState.UNMATCHED
            )
            if not should_search:
                continue

            processed_this_run += 1
            try:
                if rec.state == TrackState.FAILED and rec.video_id:
                    rec.transition(TrackState.MATCHED)
                    seen_video_ids.add(rec.video_id)
                else:
                    rec.transition(TrackState.SEARCHING)
                    video_id = find_track(yt, song)
                    if not video_id:
                        rec.transition(TrackState.UNMATCHED)
                        print(f"[{idx}/{total}] No match: {song}", flush=True)
                    elif video_id in seen_video_ids:
                        rec.transition(TrackState.DUPLICATE_SKIPPED, video_id=video_id)
                        print(f"[{idx}/{total}] Duplicate skipped: {song} ({video_id})", flush=True)
                    else:
                        rec.transition(TrackState.MATCHED, video_id=video_id)
                        seen_video_ids.add(video_id)
                        if idx % 25 == 0 or processed_this_run <= 5:
                            print(f"[{idx}/{total}] Matched: {song} ({video_id})", flush=True)

                if processed_this_run % 25 == 0:
                    save_progress(progress_path, session)
                time.sleep(args.delay)
            except Exception as exc:
                err_msg = sanitize_log_text(str(exc))
                if rec.state == TrackState.SEARCHING:
                    rec.transition(TrackState.FAILED, error=err_msg)
                print(f"[{idx}/{total}] Search error on '{song}': {err_msg}", flush=True)
                save_progress(progress_path, session)
                time.sleep(3.0)

        if stop_requested:
            session.transition(SessionState.INTERRUPTED)
        save_progress(progress_path, session)
        unmatched_count = write_unmatched(unmatched_path, session)
        session.transition(SessionState.COMPLETED)
        print_summary(session)
        print(
            f"Search-only checkpoint saved to {progress_path}. Unmatched: {unmatched_count}.",
            flush=True,
        )
        return 0

    session.transition(SessionState.AUTHENTICATING)
    try:
        validate_auth_file(auth_path)
        yt = YTMusic(str(auth_path))
        if not session.playlist_id:
            created = yt.create_playlist(
                args.title,
                args.description,
                privacy_status=args.privacy,
            )
            if not isinstance(created, str) or not created:
                raise RuntimeError(f"create_playlist failed: {sanitize_log_text(str(created))}")
            session.playlist_id = created
            save_progress(progress_path, session)
            print(
                f"Created playlist '{args.title}' (ID: {session.playlist_id}, privacy: {args.privacy})",
                flush=True,
            )
            print(f"Playlist URL: https://music.youtube.com/playlist?list={session.playlist_id}", flush=True)
        else:
            print(f"Resuming playlist ID: {session.playlist_id}", flush=True)
            try:
                remote_ids = sync_remote_playlist_ids(yt, session.playlist_id)
                session.playlist_video_ids.update(remote_ids)
                print(f"Synced {len(remote_ids)} existing video IDs from remote playlist.", flush=True)
            except Exception as exc:
                if is_auth_error(exc):
                    raise
                print(
                    f"Warning: could not sync existing playlist tracks "
                    f"({sanitize_log_text(str(exc))}); continuing with local checkpoint.",
                    flush=True,
                )
    except Exception as exc:
        session.transition(SessionState.ABORTED)
        print(
            f"Authentication or playlist setup failed: {sanitize_log_text(str(exc))}",
            file=sys.stderr,
        )
        return 1

    session.transition(SessionState.PLAYLIST_READY)

    previously_matched = [
        session.tracks[song]
        for song in songs
        if session.tracks[song].state == TrackState.MATCHED
    ]
    if previously_matched:
        print(f"Flushing {len(previously_matched)} MATCHED tracks from checkpoint...", flush=True)
        session.transition(SessionState.FLUSHING)
        for i in range(0, len(previously_matched), args.batch_size):
            if stop_requested:
                break
            chunk = previously_matched[i : i + args.batch_size]
            try:
                added, dups, failed = flush_matched_tracks(yt, session, chunk, progress_path)
                print(
                    f"--> Checkpoint flush [{min(i + args.batch_size, len(previously_matched))}/"
                    f"{len(previously_matched)}]: added={added}, duplicates={dups}, failed={failed}",
                    flush=True,
                )
                time.sleep(DEFAULT_BATCH_DELAY)
            except Exception as exc:
                if is_auth_error(exc):
                    save_progress(progress_path, session)
                    session.transition(SessionState.ABORTED)
                    print(
                        "Session expired during checkpoint flush. Run 'echo-crate auth' and re-run.",
                        file=sys.stderr,
                    )
                    return 1
                raise

    if not stop_requested and session.state in (SessionState.PLAYLIST_READY, SessionState.FLUSHING):
        session.transition(SessionState.RUNNING)

    # Use a dedicated unauthenticated client for search so personalized/region-gated
    # overlays on signed-in accounts never distort search ranking or null out top results.
    yt_search = YTMusic()
    pending_batch: list[TrackRecord] = []
    total = len(songs)
    processed_this_run = 0

    for idx, song in enumerate(songs, start=1):
        if stop_requested:
            break
        if args.limit is not None and processed_this_run >= args.limit:
            break

        rec = session.tracks[song]
        should_search = rec.state in (TrackState.PENDING, TrackState.FAILED) or (
            args.retry_unmatched and rec.state == TrackState.UNMATCHED
        )
        if not should_search:
            continue

        processed_this_run += 1
        try:
            if rec.state == TrackState.FAILED and rec.video_id:
                rec.transition(TrackState.MATCHED)
                pending_batch.append(rec)
                print(f"[{idx}/{total}] Re-queued failed add: {song}", flush=True)
            else:
                rec.transition(TrackState.SEARCHING)
                video_id = find_track(yt_search, song)
                if not video_id:
                    rec.transition(TrackState.UNMATCHED)
                    print(f"[{idx}/{total}] No match: {song}", flush=True)
                elif video_id in session.playlist_video_ids or any(
                    r.video_id == video_id for r in pending_batch
                ):
                    rec.transition(TrackState.DUPLICATE_SKIPPED, video_id=video_id)
                    print(f"[{idx}/{total}] Duplicate skipped: {song} ({video_id})", flush=True)
                else:
                    rec.transition(TrackState.MATCHED, video_id=video_id)
                    pending_batch.append(rec)
                    print(f"[{idx}/{total}] Matched: {song} ({video_id})", flush=True)

            if len(pending_batch) >= args.batch_size:
                session.transition(SessionState.FLUSHING)
                added, dups, failed = flush_matched_tracks(
                    yt, session, pending_batch, progress_path
                )
                print(
                    f"--> Batch write complete: added={added}, duplicates={dups}, failed={failed}",
                    flush=True,
                )
                pending_batch.clear()
                session.transition(SessionState.RUNNING)
                time.sleep(DEFAULT_BATCH_DELAY)
            elif processed_this_run % 10 == 0:
                save_progress(progress_path, session)

            time.sleep(args.delay)
        except Exception as exc:
            if is_auth_error(exc):
                if rec.state == TrackState.SEARCHING:
                    rec.transition(TrackState.FAILED, error="Authentication expired")
                save_progress(progress_path, session)
                session.transition(SessionState.ABORTED)
                print(
                    f"\nAuthentication expired at [{idx}/{total}]. "
                    "Run 'echo-crate auth' to refresh credentials, then re-run to resume.",
                    file=sys.stderr,
                )
                return 1

            err_msg = sanitize_log_text(str(exc))
            if rec.state == TrackState.SEARCHING:
                rec.transition(TrackState.FAILED, error=err_msg)
            print(f"[{idx}/{total}] Error on '{song}': {err_msg}", flush=True)
            save_progress(progress_path, session)
            time.sleep(3.0)

    if pending_batch:
        session.transition(SessionState.FLUSHING)
        try:
            added, dups, failed = flush_matched_tracks(yt, session, pending_batch, progress_path)
            print(
                f"--> Final batch write complete: added={added}, duplicates={dups}, failed={failed}",
                flush=True,
            )
        except Exception as exc:
            save_progress(progress_path, session)
            session.transition(SessionState.ABORTED)
            print(f"Final flush aborted: {sanitize_log_text(str(exc))}", file=sys.stderr)
            return 1
        pending_batch.clear()

    if stop_requested:
        session.transition(SessionState.INTERRUPTED)

    save_progress(progress_path, session)
    unmatched_count = write_unmatched(unmatched_path, session)
    session.transition(SessionState.COMPLETED)

    print_summary(session)
    print(f"Unmatched songs ({unmatched_count}) saved to {unmatched_path}.", flush=True)
    if session.playlist_id:
        print(f"Playlist URL: https://music.youtube.com/playlist?list={session.playlist_id}", flush=True)
    if stop_requested:
        print("Interrupted cleanly. Re-run to resume from the exact checkpoint.", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    # No arguments -> launch the guided wizard for non-technical users
    if not raw_argv:
        return run_wizard()

    # Backwards-compatible shorthand: flags directly without 'sync' (e.g., `echo-crate --input ...`)
    if raw_argv[0].startswith("-") and raw_argv[0] not in {"-h", "--help"}:
        raw_argv = ["sync", *raw_argv]

    parser = build_arg_parser()
    args = parser.parse_args(raw_argv)

    if args.command == "wizard":
        return run_wizard()
    if args.command == "extract":
        return run_extract(args)
    if args.command == "auth":
        return run_auth(args)
    if args.command == "sync":
        return run_sync(args)

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
