# echo-crate

Turn any folder of local music files or exported song list into a YouTube Music playlist.

`echo-crate` handles the entire workflow in one tool:
1. **Extract** song names directly from your music folders (reading embedded ID3/MP4/FLAC metadata tags with automatic filename fallback), `.zip` archives, Apple Music / iTunes `.xml` exports, Word tables (`.docx`), spreadsheets (`.csv`), M3U playlists (`.m3u` / `.m3u8`), or text files into a clean `songs.txt`.
2. **Sign in** once using your browser's YouTube Music request headers.
3. **Sync** every unique song to a YouTube Music playlist in crash-safe batches that resume automatically if interrupted.

## Quick Start (No Coding Required)

### 1. Install Python (if you do not have it)
Download Python 3.11 or newer from [python.org/downloads](https://www.python.org/downloads/). On Windows, check **Add python.exe to PATH** during installation.

### 2. Install echo-crate
Open a terminal (Command Prompt / PowerShell on Windows, Terminal on macOS or Linux) and run:

```bash
git clone <repo-url>
cd echo-crate
python3 -m venv .venv
```

Activate the environment and install:

- **macOS / Linux:**
  ```bash
  source .venv/bin/activate
  pip install -e .
  ```
- **Windows (PowerShell):**
  ```powershell
  .venv\Scripts\Activate.ps1
  pip install -e .
  ```

### 3. Run the Guided Wizard
Type one command:

```bash
echo-crate
```

The wizard walks you through three prompts:
1. Drag and drop your `Music` folder (or song list file) into the terminal. `echo-crate` scans it, removes voice notes, download tags, and duplicates, and saves a clean `songs.txt`.
2. Follow the on-screen browser steps to save `browser.json` (your YouTube Music login headers stay strictly on your own computer).
3. Enter a playlist name and choose Private, Unlisted, or Public.

If your internet drops or you press `Ctrl+C`, run `echo-crate` again later and it resumes from the last completed song without adding duplicates.

## Command Reference

Power users can run each stage independently.

### 1. Extract songs into a clean file
Scan one or more local music folders (including subfolders), audio files, `.zip` archives, or library exports into `songs.txt` or `songs.csv`. When scanning audio files, `echo-crate` reads embedded `Artist` and `Title` tags (ID3, MP4, FLAC, OGG, WAV, WMA) first and falls back to cleaning filenames when tags are missing:

```bash
# Scan one or more local music directories (reads embedded tags + filenames)
echo-crate extract ~/Music -o songs.txt
echo-crate extract ~/Music /media/usb/Tracks -o songs.txt

# Scan a zipped music folder or Apple Music / iTunes XML export
echo-crate extract phone_music.zip -o songs.txt
echo-crate extract Library.xml -o songs.txt

# Convert a Word table, spreadsheet, or M3U playlist
echo-crate extract catalog.docx -o songs.txt
echo-crate extract library.csv -o songs.txt
echo-crate extract favorites.m3u8 -o songs.csv
```

Pass `--filename-only` to skip reading embedded tags, `--raw` to keep uncleaned names, or `--preview 25` to inspect the first 25 extracted tracks.

### 2. Set up YouTube Music authentication
```bash
echo-crate auth
```

This guides you through copying **Request Headers** from a signed-in `POST` request to `music.youtube.com/youtubei/v1/browse`, cleans common Chrome/Firefox copy-paste quirks, locks `browser.json` to `0600` (owner-only), and verifies the login immediately.

### 3. Sync tracks to YouTube Music
Preview cleaned tracks or validate your setup first:

```bash
echo-crate sync --input songs.txt --preview 30
echo-crate sync --input songs.txt --dry-run
```

Create a playlist and sync all songs:

```bash
echo-crate sync --input songs.txt --title "Local Crate" --privacy PRIVATE
```

Append into an existing playlist, test with a small limit, or pre-resolve track IDs without signing in yet:

```bash
echo-crate sync --input songs.txt --playlist-id PLxxxxxxxxxxxx --limit 25
echo-crate sync --input ~/Music --search-only --delay 0.4
```

### Sync Flags

| Flag | Default | Purpose |
| --- | --- | --- |
| `--input`, `-i` | `songs.txt` | Input file (`.txt`, `.docx`, `.csv`, `.m3u`/`.m3u8`) or audio folder |
| `--auth` | `browser.json` | Path to `browser.json` or `oauth.json` credentials |
| `--progress` | `progress.json` | Atomic crash-safe checkpoint file |
| `--unmatched` | `unmatched.txt` | Output file listing tracks with no search match |
| `--title` | `My Music Library` | Title when creating a new playlist |
| `--description` | `Imported from local music catalog with echo-crate` | Playlist description |
| `--privacy` | `PRIVATE` | Playlist visibility (`PRIVATE`, `UNLISTED`, `PUBLIC`) |
| `--playlist-id` | None | Existing playlist ID to append into |
| `--batch-size` | `50` | Number of tracks written per batch |
| `--delay` | `0.5` | Delay in seconds between search requests |
| `--preview N` | None | Print the first `N` cleaned tracks and exit |
| `--dry-run` | `false` | Check inputs, checkpoint, and credentials without network calls |
| `--search-only` | `false` | Resolve YouTube Music video IDs anonymously before signing in |
| `--retry-unmatched` | `false` | Re-search tracks previously marked `UNMATCHED` |
| `--limit N` | None | Cap the number of tracks processed in a single run |

## How It Avoids Common Pitfalls

- **Explicit state machines:** Track (`TrackState`) and session (`SessionState`) lifecycles enforce validated transitions. Tracks remain `MATCHED` until YouTube confirms `SUCCEEDED`, so an interruption mid-batch never skips un-added songs on resume.
- **Duplicate-safe batch bisection:** On resume, `echo-crate` fetches existing video IDs from the remote playlist and skips duplicates before writing. If YouTube rejects a batch of 50 due to one unavailable or region-locked track, the batch bisects recursively until the 49 valid tracks succeed and only the failing track is marked `FAILED`.
- **Credential safety:** `browser.json`, `oauth.json`, `progress.json`, and `songs.txt` are gitignored by default. Auth and checkpoint files are locked to `0600` permissions, checkpoints are written atomically (`mkstemp` + `fsync` + `os.replace`), and cookies or auth headers are stripped from logs and error records.

### Track State Machine

| State | Allowed Transitions | Meaning |
| --- | --- | --- |
| `PENDING` | `SEARCHING` | Parsed from source, not yet searched |
| `SEARCHING` | `MATCHED`, `DUPLICATE_SKIPPED`, `UNMATCHED`, `FAILED` | Search in progress (recovers to `PENDING` after a crash) |
| `MATCHED` | `ADDED`, `DUPLICATE_SKIPPED`, `FAILED` | `videoId` resolved locally, waiting for playlist confirmation |
| `ADDED` | (terminal) | Confirmed added to target playlist |
| `DUPLICATE_SKIPPED` | (terminal) | Resolved `videoId` already exists in playlist or batch |
| `UNMATCHED` | `SEARCHING` (with `--retry-unmatched`) | No matching song or video returned |
| `FAILED` | `SEARCHING`, `MATCHED` | Transient network or write rejection, retried automatically on resume |

## Development

```bash
pip install -e ".[dev]"
pytest -v
```

## License

MIT. See [LICENSE](LICENSE).
