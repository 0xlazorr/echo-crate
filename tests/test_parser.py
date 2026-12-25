"""Tests for multi-format catalog parsing, extraction, and header normalization."""

import zipfile
from pathlib import Path

from echo_crate.auth import normalize_pasted_headers
from echo_crate.cli import main as cli_main
from echo_crate.parser import clean_title, extract_catalog_to_file, is_junk, parse_catalog


def test_junk_filters_drop_noise_and_keep_camelcase_songs() -> None:
    assert is_junk("AUD-20230412-WA0019")
    assert is_junk("PTT-20230412-WA0002")
    assert is_junk("011531cnsuhrxwtrih2cc8")
    assert is_junk("efxk8d6zvff2zrv1z2 (1)")
    assert is_junk("VNsor4NRFFKi.128")
    assert is_junk("13-JUS~1")
    assert is_junk("MP3")
    assert is_junk("A  (120 songs)")

    assert not is_junk("MidnightDrivebyCoastalBand")
    assert not is_junk("SampleArtistSampleSongVideoRingtone")


def test_clean_title_preserves_numeric_artists_and_strips_noise() -> None:
    assert clean_title("21 Savage - Sample Track (ExampleSite.com)") == "21 Savage - Sample Track"
    assert clean_title("50 Cent - Sample Anthem") == "50 Cent - Sample Anthem"
    assert clean_title("7 rings (Explicit) - Sample Artist") == "7 rings - Sample Artist"
    assert clean_title("3 Doors Down - Sample Rock Song") == "3 Doors Down - Sample Rock Song"
    assert clean_title("2 Chainz SAMPLE feat Guest_AbCdEf1234_Tag") == "2 Chainz SAMPLE feat Guest"
    assert clean_title("98 Degrees - Sample Ballad (Official Video)") == "98 Degrees - Sample Ballad"
    assert clean_title("01 Sample Artist - sample track (1)") == "Sample Artist - sample track"
    assert clean_title("10. Sample Title - Artist Name %28128kbps%29") == "Sample Title - Artist Name"
    assert clean_title("16 - Classic Band - Classic Song") == "Classic Band - Classic Song"
    assert clean_title("BandName–SampleTrackTitle(OfficialVideoRemastered)_812") == "Band Name Sample Track Title"
    assert clean_title("Artist_One_-_Track_Title_Official_Lyric_Video.site_.co_") == "Artist One Track Title"
    assert clean_title("J.I. - Sample Song (Official Music Video)(MP3_320K)") == "J.I. - Sample Song"
    assert clean_title("2Pac=SampleTrack") == "2Pac Sample Track"


def test_parse_csv_m3u_docx_and_directory(tmp_path: Path) -> None:
    csv_file = tmp_path / "library.csv"
    csv_file.write_text(
        "Artist,Title\nArtist One,Track Alpha\nArtist Two,Track Beta\nArtist One,Track Alpha\n",
        encoding="utf-8",
    )
    assert parse_catalog(csv_file) == ["Artist One - Track Alpha", "Artist Two - Track Beta"]

    m3u_file = tmp_path / "playlist.m3u8"
    m3u_file.write_text(
        "#EXTM3U\n#EXTINF:210,Synth Duo - Night Drive\n/music/01_night.mp3\n/music/02-Singer-Ballad-(ExampleBlog.com).mp3\n",
        encoding="utf-8",
    )
    assert parse_catalog(m3u_file) == ["Synth Duo - Night Drive", "Singer Ballad"]

    music_dir = tmp_path / "music"
    music_dir.mkdir()
    (music_dir / "01_Band_Name_-_Signal.mp3").write_bytes(b"")
    (music_dir / "02_Acoustic_Tune.flac").write_bytes(b"")
    (music_dir / "AUD-20240101-WA0001.mp3").write_bytes(b"")
    (music_dir / "readme.txt").write_text("ignore", encoding="utf-8")
    assert parse_catalog(music_dir) == ["Band Name Signal", "Acoustic Tune"]

    docx_file = tmp_path / "catalog.docx"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:tbl>"
        "<w:tr><w:tc><w:p><w:r><w:t>#</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>Song Title</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>Format</w:t></w:r></w:p></w:tc></w:tr>"
        "<w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>03 Vocalist - Quiet Echo</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>MP3</w:t></w:r></w:p></w:tc></w:tr>"
        "</w:tbl></w:body></w:document>"
    )
    with zipfile.ZipFile(docx_file, "w") as zf:
        zf.writestr("word/document.xml", xml)
    assert parse_catalog(docx_file) == ["Vocalist - Quiet Echo"]


def test_extract_catalog_to_file_and_cli_extract(tmp_path: Path) -> None:
    music_dir = tmp_path / "crate"
    music_dir.mkdir()
    (music_dir / "01_Artist_Alpha_-_Song_One_(ExampleSite.com).mp3").write_bytes(b"")
    (music_dir / "02_Artist_Alpha_-_Song_One_(1).m4a").write_bytes(b"")
    (music_dir / "03_Artist_Beta_-_Song_Two.flac").write_bytes(b"")
    (music_dir / "AUD-20250101-WA0005.mp3").write_bytes(b"")

    out_txt = tmp_path / "songs.txt"
    report = extract_catalog_to_file(music_dir, out_txt)
    assert report.raw_count == 4
    assert report.junk_dropped == 1
    assert report.duplicates_removed == 1
    assert report.written_count == 2
    assert report.formats_found == {"FLAC": 1, "M4A": 1, "MP3": 2}
    assert out_txt.read_text(encoding="utf-8").splitlines() == [
        "Artist Alpha Song One",
        "Artist Beta Song Two",
    ]

    out_csv = tmp_path / "songs.csv"
    rc = cli_main(["extract", str(music_dir), "--output", str(out_csv), "--preview", "0"])
    assert rc == 0
    assert out_csv.read_text(encoding="utf-8").splitlines() == [
        "title",
        "Artist Alpha Song One",
        "Artist Beta Song Two",
    ]


def test_extract_reads_embedded_tags_zip_and_itunes_xml(tmp_path: Path, monkeypatch) -> None:
    import plistlib
    from types import SimpleNamespace
    import echo_crate.parser as parser_mod

    music_dir = tmp_path / "tagged_music"
    music_dir.mkdir()
    tagged_file = music_dir / "track04_random.mp3"
    tagged_file.write_bytes(b"fake-mp3")
    untagged_file = music_dir / "02_Fallback_Artist_-_Fallback_Song.mp3"
    untagged_file.write_bytes(b"fake-mp3")

    def fake_get(path):
        if Path(path).name == "track04_random.mp3":
            return SimpleNamespace(title="Midnight Signal", artist="Synth Runner", albumartist=None)
        return SimpleNamespace(title=None, artist=None, albumartist=None)

    monkeypatch.setattr(parser_mod.TinyTag, "get", staticmethod(fake_get))

    zip_file = tmp_path / "backup.zip"
    with zipfile.ZipFile(zip_file, "w") as zf:
        zf.writestr("Music/01_Zip_Artist_-_Zip_Track.m4a", b"")
        zf.writestr("__MACOSX/._hidden.m4a", b"")

    xml_file = tmp_path / "Library.xml"
    xml_file.write_bytes(
        plistlib.dumps(
            {
                "Tracks": {
                    "101": {"Name": "XML Ballad", "Artist": "XML Band"},
                }
            }
        )
    )

    out_txt = tmp_path / "combined.txt"
    report = extract_catalog_to_file([music_dir, zip_file, xml_file], out_txt)
    assert report.tags_used == 1
    assert report.filenames_used == 2
    assert out_txt.read_text(encoding="utf-8").splitlines() == [
        "Fallback Artist Fallback Song",
        "Synth Runner - Midnight Signal",
        "Zip Artist Zip Track",
        "XML Band - XML Ballad",
    ]


def test_normalize_pasted_headers_strips_chrome_decoded_and_trailing_notes() -> None:
    raw = (
        "cookie\n"
        "a=b\n"
        "x-client-data\n"
        "ABC123\n"
        "Decoded:\n"
        "message ClientVariations {\n"
        "  repeated int32 variation_id = [1, 2];\n"
        "}\n"
        "x-goog-authuser\n"
        "0\n"
        "x-youtube-client-version\n"
        "1.20260101.01.00 copied everything\n"
    )
    cleaned = normalize_pasted_headers(raw)
    assert "Decoded:" not in cleaned
    assert "ClientVariations" not in cleaned
    assert "copied everything" not in cleaned
    assert "1.20260101.01.00" in cleaned
