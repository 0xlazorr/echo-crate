"""Catalog ingestion, audio metadata extraction, and universal filename sanitization."""

from __future__ import annotations

import csv
import os
import plistlib
import re
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from tinytag import TinyTag

AUDIO_EXTENSIONS = {
    ".mp3",
    ".m4a",
    ".flac",
    ".wav",
    ".aac",
    ".ogg",
    ".opus",
    ".wma",
}

SKIP_EXACT = {
    "MP3",
    "M4A",
    "FLAC",
    "AAC",
    "WMA",
    "WAV",
    "OGG",
    "OPUS",
    "#",
    "Song Title",
    "Track",
    "Title",
    "Format",
    "Total Songs",
    "-",
    "ring",
    "song-1",
}

JUNK_PATTERNS_CI = [
    re.compile(r"^(?:AUD|PTT)-\d{8}-WA\d+", re.IGNORECASE),
    re.compile(r"^[0-9a-f]{16,}(?:-[0-9a-f]{16,})?$", re.IGNORECASE),
    re.compile(r"^n[0-9a-f]{20,}", re.IGNORECASE),
    re.compile(r"^\d+(?:_\d+)?$"),
    re.compile(r"^tumblr_", re.IGNORECASE),
    re.compile(r"^[A-Za-z0-9]{10,}\.\d+$"),
    re.compile(r"^[A-Z0-9-]+~\d+(?:\(\d+\))?$", re.IGNORECASE),
]

JUNK_LOWER_HASH_RE = re.compile(r"^(?=.*[0-9])(?=.*[a-z])[0-9a-z]{16,}\s*(?:\(\d+\))?$")

PRESERVE_CAMEL_TOKENS = {
    "YouTube",
    "SoundCloud",
    "iPhone",
    "McCartney",
    "McCoy",
    "LaMontagne",
    "DeVito",
    "DeBurgh",
}

# Universal leading track-number prefixes:
# - Zero-padded numbers ("01 Song", "008. Song", "01-Song")
# - Disc-track pairs ("1-02 Song", "2.05. Song")
# - Explicit punctuation separators ("10. Song", "16 - Song", "04_Song")
# Plain unpadded numbers followed by a space ("21 Savage", "50 Cent", "7 rings",
# "98 Degrees", "3 Doors Down") are preserved.
LEADING_TRACK_NUM_RE = re.compile(
    r"^(?:"
    r"0\d{1,3}[\s._-]+|"
    r"\d{1,2}[-.]\d{1,2}\.?[\s._-]+|"
    r"\d{1,4}\.[\s_-]+|"
    r"\d{1,4}\s*-\s+|"
    r"\d{1,4}_+"
    r")(?=\S)"
)

GENERIC_DOMAIN_RE = re.compile(
    r"(?:[\[\(\s._-])*"
    r"(?:(?:www|music|movies|dl|cdn)\.)?"
    r"[A-Za-z0-9-]{2,}[\s_]*\.[\s_]*"
    r"(?:com|net|org|info|online|tv|xyz|pk|club|pm|biz|cz|ng|co|uk|ru)"
    r"(?:[\s_]*\.[\s_]*(?:ng|uk|au|za))?"
    r"(?:[\s_\]\)])*",
    re.IGNORECASE,
)

NOISE_PATTERNS = [
    re.compile(r"\[@[^\]]+\]", re.IGNORECASE),
    re.compile(r"@[A-Za-z0-9_]{3,}\b"),
    re.compile(r"^MP3[\s_-]+", re.IGNORECASE),
    re.compile(r"-youtube-[A-Za-z0-9_-]{8,}(?:-\d+)*$", re.IGNORECASE),
    re.compile(r"_(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{8,12}_[A-Za-z]{2,4}$"),
    re.compile(r"(?:\s*-\s*Copy(?:\s*\(\d+\))?)+$", re.IGNORECASE),
    re.compile(r"-(?:fixed|file)-\d+\b", re.IGNORECASE),
    re.compile(r"-\d{6,10}$"),
    re.compile(r"[\s_]+mp3[\s_]+\d{3,6}\b", re.IGNORECASE),
    re.compile(r"\(\s*MP3[\s_]*\d{2,3}K(?:bps)?\s*\)", re.IGNORECASE),
    re.compile(r"\bMP3[\s_]*\d{2,3}K(?:bps)?\b", re.IGNORECASE),
    re.compile(r"\(\s*\d{2,3}\s*k(?:bps)?\s*\)", re.IGNORECASE),
    re.compile(r"\(\s*320\s*\)"),
    re.compile(r"\(\s*\d{3,4}p\s*\)", re.IGNORECASE),
    re.compile(r"\.(?:mp3|m4a|wmv|flac|mp4|wav|aac|ogg|opus)\b", re.IGNORECASE),
    re.compile(r"\bmp4\.", re.IGNORECASE),
    re.compile(r"\b[0-9a-f]{8}(?:_\d+)?(?:\(\d+\))?$", re.IGNORECASE),
    re.compile(r"_\d{2,4}$"),
    re.compile(r"\(\s*New\s*\)", re.IGNORECASE),
    re.compile(r"\bNew\s+Song\b", re.IGNORECASE),
    re.compile(r"\(\s*20\d{2}\s*\)\s*Song\b", re.IGNORECASE),
    re.compile(
        r"\b(?:"
        r"OfficialMusicVideo|OfficialVideoRemastered|OfficialHDVideo|"
        r"OfficialLyric(?:s)?Video|OfficialAudioVideoHD|OfficialAudio|"
        r"OfficialVideo|LyricsLyricVideo|Lyric(?:s)?Video|MusicVideo|"
        r"VideoRingtone"
        r")\b",
        re.IGNORECASE,
    ),
]

POST_SPLIT_NOISE_PATTERNS = [
    re.compile(
        r"\b(?:"
        r"Official\s*(?:Music\s*|HD\s*|Audio\s*)?Video(?:\s*HD)?|"
        r"Official\s*Audio|"
        r"Official\s*Lyric(?:s)?\s*Video|"
        r"Lyric(?:s)?\s*Video|"
        r"Music\s*Video|"
        r"Video\s*Ringtone|"
        r"Visualizer|"
        r"HD\s*Video|"
        r"Lyrics|"
        r"Audio|"
        r"Explicit|"
        r"Uncensored|"
        r"Clean|"
        r"(?:\d{4}\s+)?Remastered(?:\s*Version)?|"
        r"M\s+V|"
        r"(?:HQ\s+)?MP3"
        r")\b",
        re.IGNORECASE,
    ),
]


@dataclass
class ExtractionReport:
    """Summary returned when extracting one or more music sources to a clean song file."""

    sources: list[Path]
    output: Path
    raw_count: int
    junk_dropped: int
    duplicates_removed: int
    written_count: int
    tags_used: int = 0
    filenames_used: int = 0
    formats_found: dict[str, int] = field(default_factory=dict)


def is_junk(line: str) -> bool:
    """Return True if a raw entry is non-music noise (voice notes, hashes, headers)."""
    if not line or line in SKIP_EXACT:
        return True
    if line.isdigit():
        return True
    if re.match(r"^[A-Z0-9\s&]+\(\d+\s+songs\)$", line):
        return True
    if re.match(r"^[\d,]+$", line):
        return True
    if JUNK_LOWER_HASH_RE.search(line):
        return True
    for pat in JUNK_PATTERNS_CI:
        if pat.search(line):
            return True
    return False


def _split_camel_token(token: str, *, force_split: bool) -> str:
    if token in PRESERVE_CAMEL_TOKENS:
        return token
    transitions = len(re.findall(r"[a-z][A-Z]", token))
    if transitions == 0:
        return token
    if not force_split and (len(token) < 12 or transitions < 2):
        return token
    out = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", token)
    out = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", out)
    out = re.sub(r"(?<=\d)(?=[A-Z][a-z])", " ", out)
    out = re.sub(r"(?<=[A-Za-z0-9])(?=(?:ft|feat)\.)", " ", out, flags=re.IGNORECASE)
    out = re.sub(r"((?:ft|feat)\.)(?=[A-Za-z0-9])", r"\1 ", out, flags=re.IGNORECASE)
    return out


def clean_title(raw: str) -> str:
    """Normalize a messy filename or track export line into a clean search query."""
    s = unicodedata.normalize("NFC", urllib.parse.unquote(raw)).strip()
    originally_no_spaces = " " not in s

    s = re.sub(r"(?<!\d{4}-\d{2})(?:-[12])+$", "", s)
    s = re.sub(r"\s*\(\d+\)\s*$", "", s)
    s = GENERIC_DOMAIN_RE.sub(" ", s)
    s = LEADING_TRACK_NUM_RE.sub("", s)

    for pat in NOISE_PATTERNS:
        s = pat.sub(" ", s)

    s = s.replace("=", " - ").replace("~", " - ")
    s = s.replace("_", " ").replace("+", " ")
    s = re.sub(r"[\[\]\(\)\{\}]", " ", s)
    s = re.sub(r"(?<=\S)[–—](?=\S)", " - ", s)

    if originally_no_spaces and "-" in s:
        s = s.replace("-", " ")

    tokens = s.split()
    force_camel = originally_no_spaces or any(
        len(tok) >= 14 and len(re.findall(r"[a-z][A-Z]", tok)) >= 2 for tok in tokens
    )
    tokens = [_split_camel_token(tok, force_split=force_camel) for tok in tokens]
    s = " ".join(tokens)

    for pat in POST_SPLIT_NOISE_PATTERNS:
        s = pat.sub(" ", s)

    s = re.sub(r"(?<!\d{4}-\d{2})(?:\s+-[12]|-[12])+$", "", s)
    s = re.sub(r"\s*\bOfficial\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*-\s*(?:-\s*)+", " - ", s)
    s = re.sub(r"\s+", " ", s).strip(" -–—.,")
    return s


def read_audio_tag(filepath: Path) -> str | None:
    """Extract 'Artist - Title' (or 'Title') from embedded audio metadata tags via TinyTag."""
    try:
        tag = TinyTag.get(filepath)
    except Exception:
        return None
    title = (tag.title or "").strip()
    artist = (tag.artist or tag.albumartist or "").strip()
    if title and artist:
        if artist.lower() in title.lower():
            return title
        return f"{artist} - {title}"
    if title:
        return title
    return None


def _read_docx(filepath: Path) -> list[str]:
    with zipfile.ZipFile(filepath) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    titles: list[str] = []
    for tbl in root.findall(".//w:tbl", ns):
        for tr in tbl.findall(".//w:tr", ns):
            cells = [
                "".join(t.text for t in c.findall(".//w:t", ns) if t.text).strip()
                for c in tr.findall("./w:tc", ns)
            ]
            if len(cells) >= 2 and cells[0].isdigit():
                titles.append(cells[1])
    if titles:
        return titles
    return [
        "".join(t.text for t in p.findall(".//w:t", ns) if t.text).strip()
        for p in root.findall(".//w:p", ns)
    ]


def _read_csv(filepath: Path) -> list[str]:
    titles: list[str] = []
    with filepath.open("r", encoding="utf-8", errors="ignore", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            return titles
        fields = {name.strip().lower(): name for name in reader.fieldnames}
        title_col = next(
            (fields[k] for k in ("song title", "title", "song", "track", "name") if k in fields),
            None,
        )
        artist_col = next(
            (fields[k] for k in ("artist", "artists", "artist name") if k in fields),
            None,
        )
        for row in reader:
            if title_col and artist_col:
                artist = (row.get(artist_col) or "").strip()
                title = (row.get(title_col) or "").strip()
                if artist and title:
                    titles.append(f"{artist} - {title}")
                elif title:
                    titles.append(title)
            elif title_col:
                val = (row.get(title_col) or "").strip()
                if val:
                    titles.append(val)
            else:
                first_non_empty = next((v.strip() for v in row.values() if v and v.strip()), "")
                if first_non_empty:
                    titles.append(first_non_empty)
    return titles


def _read_m3u(filepath: Path) -> list[str]:
    titles: list[str] = []
    pending_extinf: str | None = None
    with filepath.open("r", encoding="utf-8", errors="ignore") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#EXTM3U"):
                continue
            if line.startswith("#EXTINF:"):
                parts = line.split(",", 1)
                if len(parts) == 2 and parts[1].strip():
                    pending_extinf = parts[1].strip()
                continue
            if line.startswith("#"):
                continue
            if pending_extinf:
                titles.append(pending_extinf)
                pending_extinf = None
            else:
                titles.append(Path(line).stem)
    if pending_extinf:
        titles.append(pending_extinf)
    return titles


def _read_itunes_xml(filepath: Path) -> list[str]:
    """Read track Artist + Name entries from an Apple Music / iTunes Library XML export."""
    with filepath.open("rb") as f:
        plist = plistlib.load(f)
    tracks = plist.get("Tracks") if isinstance(plist, dict) else None
    if not isinstance(tracks, dict):
        return []
    titles: list[str] = []
    for meta in tracks.values():
        if not isinstance(meta, dict):
            continue
        name = str(meta.get("Name") or "").strip()
        artist = str(meta.get("Artist") or "").strip()
        if artist and name:
            titles.append(f"{artist} - {name}")
        elif name:
            titles.append(name)
    return titles


def _read_zip(filepath: Path) -> tuple[list[str], dict[str, int]]:
    titles: list[str] = []
    formats: Counter[str] = Counter()
    with zipfile.ZipFile(filepath) as zf:
        for name in sorted(zf.namelist()):
            entry = Path(name)
            if entry.name.startswith(".") or "__MACOSX" in entry.parts:
                continue
            if entry.suffix.lower() in AUDIO_EXTENSIONS:
                titles.append(entry.stem)
                formats[entry.suffix.lower().lstrip(".").upper()] += 1
    return titles, dict(formats)


def _read_directory(
    dirpath: Path, *, prefer_tags: bool = True
) -> tuple[list[str], dict[str, int], int, int]:
    titles: list[str] = []
    formats: Counter[str] = Counter()
    tags_used = 0
    filenames_used = 0

    for path in sorted(dirpath.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        formats[path.suffix.lower().lstrip(".").upper()] += 1
        tag_title = read_audio_tag(path) if prefer_tags else None
        if tag_title:
            titles.append(tag_title)
            tags_used += 1
        else:
            titles.append(path.stem)
            filenames_used += 1
    return titles, dict(formats), tags_used, filenames_used


def read_raw_entries(
    source: str | os.PathLike[str],
    *,
    prefer_tags: bool = True,
) -> list[str]:
    """Read raw track strings from a folder, audio file, .zip, .xml, .docx, .csv, .m3u, or .txt."""
    path = Path(source).expanduser()
    if path.is_dir():
        titles, _, _, _ = _read_directory(path, prefer_tags=prefer_tags)
        return titles

    suffix = path.suffix.lower()
    if suffix in AUDIO_EXTENSIONS:
        tag_title = read_audio_tag(path) if prefer_tags else None
        return [tag_title or path.stem]
    if suffix == ".zip":
        titles, _ = _read_zip(path)
        return titles
    if suffix == ".xml":
        return _read_itunes_xml(path)
    if suffix == ".docx":
        return _read_docx(path)
    if suffix == ".csv":
        return _read_csv(path)
    if suffix in {".m3u", ".m3u8"}:
        return _read_m3u(path)
    with path.open("r", encoding="utf-8", errors="ignore") as f:
        return [line.strip() for line in f]


def parse_catalog(
    source: str | os.PathLike[str],
    *,
    prefer_tags: bool = True,
) -> list[str]:
    """Load, filter, sanitize, and case-insensitively deduplicate tracks from any supported source."""
    seen: set[str] = set()
    cleaned_songs: list[str] = []
    for raw_line in read_raw_entries(source, prefer_tags=prefer_tags):
        line = raw_line.strip()
        if is_junk(line):
            continue
        title = clean_title(line)
        if len(title) < 3:
            continue
        key = title.lower()
        if key not in seen:
            seen.add(key)
            cleaned_songs.append(title)
    return cleaned_songs


def extract_catalog_to_file(
    sources: str | os.PathLike[str] | Sequence[str | os.PathLike[str]],
    output: str | os.PathLike[str],
    *,
    raw: bool = False,
    prefer_tags: bool = True,
) -> ExtractionReport:
    """
    Extract song names directly from one or more music folders, audio files, zip archives,
    iTunes/Apple Music XML files, Word docs, CSVs, M3U playlists, or text dumps into a
    clean songs.txt (or .csv) file ready for review or syncing.
    """
    if isinstance(sources, (str, os.PathLike)):
        src_paths = [Path(sources).expanduser()]
    else:
        src_paths = [Path(s).expanduser() for s in sources]

    out_path = Path(output).expanduser()
    raw_entries: list[str] = []
    formats_found: Counter[str] = Counter()
    tags_used = 0
    filenames_used = 0

    for src_path in src_paths:
        if src_path.is_dir():
            entries, fmts, t_used, f_used = _read_directory(src_path, prefer_tags=prefer_tags)
            raw_entries.extend(entries)
            formats_found.update(fmts)
            tags_used += t_used
            filenames_used += f_used
        elif src_path.suffix.lower() == ".zip":
            entries, fmts = _read_zip(src_path)
            raw_entries.extend(entries)
            formats_found.update(fmts)
            filenames_used += len(entries)
        elif src_path.suffix.lower() in AUDIO_EXTENSIONS:
            formats_found[src_path.suffix.lower().lstrip(".").upper()] += 1
            tag_title = read_audio_tag(src_path) if prefer_tags else None
            if tag_title:
                raw_entries.append(tag_title)
                tags_used += 1
            else:
                raw_entries.append(src_path.stem)
                filenames_used += 1
        else:
            raw_entries.extend(read_raw_entries(src_path, prefer_tags=prefer_tags))

    junk_dropped = 0
    duplicates_removed = 0
    seen: set[str] = set()
    results: list[str] = []

    for entry in raw_entries:
        line = entry.strip()
        if not line:
            continue
        if raw:
            key = line.lower()
            if key in seen:
                duplicates_removed += 1
                continue
            seen.add(key)
            results.append(line)
            continue

        if is_junk(line):
            junk_dropped += 1
            continue
        title = clean_title(line)
        if len(title) < 3:
            junk_dropped += 1
            continue
        key = title.lower()
        if key in seen:
            duplicates_removed += 1
            continue
        seen.add(key)
        results.append(title)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.suffix.lower() == ".csv":
        with out_path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["title"])
            for item in results:
                writer.writerow([item])
    else:
        out_path.write_text("\n".join(results) + ("\n" if results else ""), encoding="utf-8")

    return ExtractionReport(
        sources=src_paths,
        output=out_path,
        raw_count=len(raw_entries),
        junk_dropped=junk_dropped,
        duplicates_removed=duplicates_removed,
        written_count=len(results),
        tags_used=tags_used,
        filenames_used=filenames_used,
        formats_found=dict(formats_found),
    )
