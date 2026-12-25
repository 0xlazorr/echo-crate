"""Guided YouTube Music browser authentication helper."""

from __future__ import annotations

import os
import platform
import re
from pathlib import Path

from ytmusicapi import YTMusic, setup as yt_setup

from echo_crate.fsm import sanitize_log_text
from echo_crate.store import enforce_auth_file_permissions, validate_auth_file


def normalize_pasted_headers(headers_raw: str) -> str:
    """
    Clean common copy-paste artifacts from Chrome or Firefox DevTools headers,
    such as Chrome's multiline 'Decoded: message ClientVariations { ... }' block
    or accidental trailing notes on the last line.
    """
    cleaned_lines: list[str] = []
    skip_decoded = False
    for raw_line in headers_raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line == "Decoded:":
            skip_decoded = True
            continue
        if skip_decoded:
            if line == "}":
                skip_decoded = False
            continue
        cleaned_lines.append(line)

    # Strip accidental trailing note after x-youtube-client-version (e.g. "1.20260101.01.00 extra")
    for idx in range(len(cleaned_lines) - 1):
        if cleaned_lines[idx].lower() == "x-youtube-client-version":
            match = re.match(r"^(\d+\.\d+\.\d+\.\d+)\b", cleaned_lines[idx + 1])
            if match:
                cleaned_lines[idx + 1] = match.group(1)

    return "\n".join(cleaned_lines)


def run_browser_auth_setup(auth_path: Path, *, verify: bool = True) -> bool:
    """
    Walk a user through pasting YouTube Music request headers, save browser.json
    with 0600 permissions, and optionally test that the login works.
    """
    eof_hint = "Ctrl+Z then Enter" if platform.system() == "Windows" else "Ctrl+D"
    print("\n--- YouTube Music Sign-In Setup ---")
    print("1. Open https://music.youtube.com in your browser while signed in.")
    print("2. Press F12 -> open the Network tab -> type 'browse' in the filter box.")
    print("   (Click Library or Home on the page if the list is empty.)")
    print("3. Click any POST request to 'browse?prettyPrint=false' with Status 200.")
    print("   - Firefox: Right-click it -> Copy Value -> Copy Request Headers.")
    print("   - Chrome / Edge / Brave: Open the Headers tab -> scroll to Request Headers")
    print("     -> highlight every line under Request Headers -> press Ctrl+C.")
    print(f"4. Paste below, press Enter, then press {eof_hint}:\n")

    lines: list[str] = []
    while True:
        try:
            lines.append(input())
        except EOFError:
            break

    raw_text = normalize_pasted_headers("\n".join(lines))
    if not raw_text.strip():
        print("No headers were pasted. Setup cancelled.")
        return False

    try:
        yt_setup(filepath=str(auth_path), headers_raw=raw_text)
    finally:
        # Clear raw header text from local scope
        lines.clear()
        raw_text = ""

    enforce_auth_file_permissions(auth_path)
    validate_auth_file(auth_path)
    os.chmod(auth_path, 0o600)
    print(f"\nSaved credentials to {auth_path} (permissions set to 0600).")

    if verify:
        try:
            yt = YTMusic(str(auth_path))
            playlists = yt.get_library_playlists(limit=1)
            print(f"Connection check passed (found {len(playlists)}+ library playlist entries).")
        except Exception as exc:
            print(f"Warning: saved {auth_path}, but login check failed: {sanitize_log_text(str(exc))}")
            return False

    return True
