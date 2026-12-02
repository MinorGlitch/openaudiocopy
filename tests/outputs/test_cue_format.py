"""EAC 1.8's CUE format: header, line order, quoting, encodings and names."""

import sys
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path

import pytest
from PySide6.QtWidgets import QComboBox
from pytestqt.qtbot import QtBot
from support.cue_sheets import UTF8_BOM, read_sheet
from support.outputs import image_drive

from openaudiocopy.application.cue_export import standalone_cue_sheets
from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.layout.requirements import without_undetermined_gaps
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.encoding import (
    AudioTags,
    Mp3Settings,
    OpusSettings,
    OutputPreset,
)
from openaudiocopy.core.models.naming import DEFAULT_NAMING, NamingSettings
from openaudiocopy.core.models.output import (
    DEFAULT_CUE_METADATA,
    AlbumMetadata,
    CueEncoding,
    CueIndex,
    CueMetadataSettings,
    CueSheet,
    CueTrack,
    OutputMode,
)
from openaudiocopy.core.models.units import SampleFramePosition, SectorAddress
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.outputs.cue import cue_bytes, render_cue
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog

ALBUM = AlbumMetadata("Album", "Ensemble")
CUE_TYPES = {
    "noncompliant": (OutputMode.TRACKS, GapPolicy.PREVIOUS),
    "leftout": (OutputMode.TRACKS, GapPolicy.LEAVE_OUT),
    "corrected": (OutputMode.TRACKS, GapPolicy.NEXT),
    "single": (OutputMode.IMAGE, GapPolicy.NEXT),
}


def _plan(
    tmp_path: Path,
    name: str = "noncompliant",
    *,
    titles: dict[int, str] | None = None,
    album: AlbumMetadata = ALBUM,
    tags: tuple[tuple[str, str], ...] = (),
    performers: dict[int, str] | None = None,
    track_tags: dict[int, tuple[tuple[str, str], ...]] | None = None,
    cue_metadata: CueMetadataSettings = DEFAULT_CUE_METADATA,
    cue_encoding: CueEncoding = CueEncoding.UTF8,
    naming: NamingSettings = DEFAULT_NAMING,
    encodings: tuple[OutputPreset, ...] = (),
    keep_wave: bool = False,
    eac_log_compatibility: bool = False,
) -> ExtractionPlan:
    mode, policy = CUE_TYPES[name]
    drive = image_drive()
    return make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        titles if titles is not None else {1: "One", 2: "Two"},
        tmp_path,
        ExtractionSettings(gap_policy=policy),
        output_mode=mode,
        create_cue=True,
        album=album,
        tags=AudioTags(tags),
        performers=performers,
        track_tags=track_tags,
        cue_metadata=cue_metadata,
        cue_encoding=cue_encoding,
        naming=naming,
        encodings=encodings,
        keep_wave=keep_wave,
        eac_log_compatibility=eac_log_compatibility,
    )


def _sheet(plan: ExtractionPlan) -> CueSheet:
    (sheet,) = plan.output.cue_sheets
    return sheet


@pytest.mark.parametrize("name", CUE_TYPES)
def test_every_cue_type_ends_lines_with_crlf(tmp_path: Path, name: str) -> None:
    data = cue_bytes(_sheet(_plan(tmp_path, name)))
    assert data.count(b"\n") == data.count(b"\r\n") > 0
    assert not data.startswith(UTF8_BOM)


def test_header_follows_eac_order_and_quoting(tmp_path: Path) -> None:
    plan = _plan(
        tmp_path,
        tags=(
            ("COMMENT", "An album comment"),
            ("BARCODE", "5901234123457"),
            ("DATE", "1999-04-01"),
            ("GENRE", "Rock"),
            ("GENRE", "Hard Rock"),
            ("COMPOSER", "Album Composer"),
        ),
    )
    lines = read_sheet(cue_bytes(_sheet(plan))).album_lines
    assert lines[:8] == [
        "REM GENRE Rock",
        "REM DATE 1999",
        f"REM DISCID {cddb_id(plan.layout):08X}",
        f'REM COMMENT "OpenAudioCopy {version("openaudiocopy")}"',
        "CATALOG 5901234123457",
        'PERFORMER "Ensemble"',
        'TITLE "Album"',
        'REM COMPOSER "Album Composer"',
    ]
    assert lines[8].startswith("REM WARNING ")
    assert not any("CREATED_BY" in line or "SOURCE_SESSION" in line for line in lines)


def test_rem_values_are_quoted_only_when_they_contain_a_space(tmp_path: Path) -> None:
    plan = _plan(tmp_path, tags=(("GENRE", "Chamber Music"),))
    lines = read_sheet(cue_bytes(_sheet(plan))).album_lines
    assert lines[0] == 'REM GENRE "Chamber Music"'


def test_eac_log_compatibility_names_eac_in_rem_comment(tmp_path: Path) -> None:
    plan = _plan(tmp_path, eac_log_compatibility=True)
    assert 'REM COMMENT "ExactAudioCopy v1.8"\r\n' in render_cue(_sheet(plan))


def test_disc_id_of_the_album_is_kept(tmp_path: Path) -> None:
    plan = _plan(tmp_path, tags=(("CDDB_DISCID", "9a0b6d0c"),))
    text = render_cue(_sheet(plan))
    assert "REM DISCID 9A0B6D0C\r\n" in text
    assert text.count("REM DISCID") == 1


def test_codes_are_written_unquoted(tmp_path: Path) -> None:
    plan = _plan(
        tmp_path,
        tags=(("BARCODE", "5901234123457"),),
        track_tags={1: (("ISRC", "GBABC2600001"),)},
    )
    written = read_sheet(cue_bytes(_sheet(plan)))
    assert "CATALOG 5901234123457" in written.album_lines
    assert "ISRC GBABC2600001" in written.track_lines[1]


def test_text_fields_are_always_written_in_eac_order(tmp_path: Path) -> None:
    plan = _plan(tmp_path, titles={1: "", 2: "Two"}, album=AlbumMetadata())
    written = read_sheet(cue_bytes(_sheet(plan)))
    assert written.album_lines[2:5] == ['PERFORMER ""', 'TITLE ""', 'REM COMPOSER ""']
    assert written.track_lines[1][:3] == [
        'TITLE ""',
        'PERFORMER ""',
        'REM COMPOSER ""',
    ]


def test_track_without_a_performer_or_composer_names_the_albums(
    tmp_path: Path,
) -> None:
    # An empty track PERFORMER would override the album's in a CUE reader.
    plan = _plan(
        tmp_path,
        performers={2: "Guest"},
        tags=(("COMPOSER", "Album Composer"),),
    )
    written = read_sheet(cue_bytes(_sheet(plan)))
    assert written.track_lines[1][:3] == [
        'TITLE "One"',
        'PERFORMER "Ensemble"',
        'REM COMPOSER "Album Composer"',
    ]
    assert 'PERFORMER "Guest"' in written.track_lines[2]


def test_cd_text_off_leaves_text_fields_out(tmp_path: Path) -> None:
    plan = _plan(tmp_path, cue_metadata=CueMetadataSettings(include_text=False))
    text = render_cue(_sheet(plan))
    assert "TITLE" not in text and "PERFORMER" not in text and "COMPOSER" not in text
    assert "REM DISCID " in text and "REM COMMENT " in text


def test_album_text_is_cut_to_eac_length(tmp_path: Path) -> None:
    plan = _plan(tmp_path, album=AlbumMetadata("Å" * 60, "P" * 81))
    written = read_sheet(cue_bytes(_sheet(plan)))
    title = next(line for line in written.album_lines if line.startswith("TITLE "))
    assert title == 'TITLE "' + "Å" * 38 + '..."'
    assert 'PERFORMER "' + "P" * 77 + '..."' in written.album_lines


def test_flags_follow_eac_order() -> None:
    sheet = CueSheet(
        filename="album.cue",
        session_number=1,
        album=AlbumMetadata(),
        tracks=(
            CueTrack(
                number=1,
                title="",
                performer="",
                indices=(CueIndex(1, "track.wav", SampleFramePosition(0)),),
                flags=("4CH", "DCP", "PRE"),
            ),
        ),
    )
    assert "    FLAGS PRE DCP 4CH\r\n" in render_cue(sheet)


@pytest.mark.parametrize(
    ("encoding", "prefix"),
    [(CueEncoding.UTF8, b"REM"), (CueEncoding.UTF8_BOM, UTF8_BOM + b"REM")],
)
def test_utf8_encodings(tmp_path: Path, encoding: CueEncoding, prefix: bytes) -> None:
    plan = _plan(tmp_path, titles={1: "Łódź", 2: "Two"}, cue_encoding=encoding)
    data = cue_bytes(_sheet(plan))
    assert data.startswith(prefix)
    assert 'TITLE "Łódź"'.encode() in data


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows converts with its own ANSI code page"
)
def test_ansi_replaces_what_windows_1252_cannot_hold(tmp_path: Path) -> None:
    plan = _plan(
        tmp_path,
        titles={1: "Café", 2: "Łódź " + "ä" * 80},
        cue_encoding=CueEncoding.ANSI,
    )
    data = cue_bytes(_sheet(plan))
    written = read_sheet(data, "cp1252")
    assert 'TITLE "Café"' in written.track_lines[1]
    # The cut counts the bytes Windows-1252 writes: one per character.
    assert written.track_lines[2][0] == 'TITLE ".ód. ' + "ä" * 72 + '..."'
    assert data.decode("cp1252").encode("cp1252") == data
    assert (
        'REM WARNING "Characters that Windows-1252 cannot represent were replaced"'
        in written.album_lines
    )
    assert any("FILE name" in line for line in written.album_lines)


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows converts with its own ANSI code page"
)
def test_ansi_without_replacement_has_no_notice(tmp_path: Path) -> None:
    plan = _plan(tmp_path, titles={1: "Café", 2: "Two"}, cue_encoding=CueEncoding.ANSI)
    data = cue_bytes(_sheet(plan))
    assert 'TITLE "Café"'.encode("cp1252") in data
    assert b"cannot represent" not in data


def test_sheet_is_named_after_the_album_with_eac_replacements(tmp_path: Path) -> None:
    plan = _plan(tmp_path, album=AlbumMetadata('AC/DC: "Live" <1979>?', "AC/DC"))
    assert _sheet(plan).filename == "AC,DC- ''Live'' [1979].cue"
    untitled = _plan(tmp_path, album=AlbumMetadata())
    assert _sheet(untitled).filename == "Unknown Title.cue"
    template = _plan(tmp_path, naming=NamingSettings(cue="Tracks"))
    assert _sheet(template).filename == "Tracks.cue"


def test_image_sheet_keeps_the_image_name(tmp_path: Path) -> None:
    plan = _plan(tmp_path, "single")
    assert _sheet(plan).filename == "Audio image.cue"


@pytest.mark.parametrize("keep_wave", [False, True])
def test_standalone_sheets_name_the_first_preset_of_each_folder(
    tmp_path: Path, keep_wave: bool
) -> None:
    mp3 = OutputPreset("mp3", "MP3", Mp3Settings())
    opus = OutputPreset("opus", "Opus", OpusSettings(), folder="Opus")
    plan = _plan(tmp_path, encodings=(OutputPreset(), mp3, opus), keep_wave=keep_wave)
    sheets = standalone_cue_sheets(plan)

    # Kept WAV files and the MP3 files beside the first preset's have no
    # sheet of their own.
    folders = [folder for _, folder in sheets]
    assert folders == [(), ("Opus",)]
    files = {folder: read_sheet(cue_bytes(sheet)).files for sheet, folder in sheets}
    stems = [Path(file.filename).stem for file in plan.output.files]
    assert files[()] == [(stem + ".flac", "WAVE") for stem in stems]
    assert files[("Opus",)] == [(stem + ".opus", "WAVE") for stem in stems]


def test_standalone_sheets_without_presets_name_the_wav_files(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    ((sheet, folder),) = standalone_cue_sheets(plan)
    assert folder == ()
    assert sheet == _sheet(plan)


def test_missing_samples_are_filled_for_sheets_and_images(tmp_path: Path) -> None:
    omit = ExtractionSettings(missing_samples=MissingSamples.OMIT)
    drive = image_drive()
    tracks = make_plan(drive.info, drive.layout, [1, 2], {}, tmp_path, omit)
    assert tracks.effective_missing_samples == MissingSamples.OMIT
    assert not any("filled with silence" in w for w in tracks.processing_warnings)
    for plan in (
        replace(tracks, create_cue=True),
        make_plan(
            drive.info,
            drive.layout,
            [1, 2],
            {},
            tmp_path,
            omit,
            output_mode=OutputMode.IMAGE,
        ),
    ):
        assert plan.effective_missing_samples == MissingSamples.PAD_SILENCE
        assert any("filled with silence" in w for w in plan.processing_warnings)


def _open_first_pregap(start: int) -> DiscLayout:
    return DiscLayout(
        "first-pregap-unknown",
        (
            DiscTrack(1, SectorAddress(start), SectorAddress(start + 10)),
            DiscTrack(
                2,
                SectorAddress(start + 10),
                SectorAddress(start + 20),
                pregap_known=False,
            ),
        ),
        SectorAddress(start + 20),
    )


def test_undetermined_first_pregap_starts_at_sector_zero() -> None:
    layout = _open_first_pregap(32)
    layout = replace(
        layout, tracks=(replace(layout.tracks[0], pregap_known=False), layout.tracks[1])
    )
    settled = without_undetermined_gaps(layout, (1, 2))
    first, second = settled.tracks
    assert first.indices == (TrackIndex(0, SectorAddress(0)),)
    assert not first.gap_assumed
    # A later track has no TOC boundary before it to fall back on.
    assert second.indices == () and second.gap_assumed

    at_zero = _open_first_pregap(0)
    at_zero = replace(
        at_zero,
        tracks=(replace(at_zero.tracks[0], pregap_known=False), at_zero.tracks[1]),
    )
    assert without_undetermined_gaps(at_zero, (1,)).tracks[0].indices == ()


def test_assumed_first_track_indices_are_named_in_the_sheet(tmp_path: Path) -> None:
    layout = _open_first_pregap(32)
    layout = replace(
        layout,
        tracks=(
            replace(layout.tracks[0], pregap_known=False, indices_complete=False),
            replace(layout.tracks[1], pregap_known=True),
        ),
    )
    settled = without_undetermined_gaps(layout, (1,))
    drive = image_drive()
    plan = make_plan(
        drive.info,
        settled,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(gap_policy=GapPolicy.NEXT),
        create_cue=True,
    )
    warnings = _sheet(plan).warnings
    assert (
        "Track 01: its higher indices could not be determined; it is treated as "
        "having none" in warnings
    )


def test_encoding_preference_is_offered_and_saved(qtbot: QtBot, tmp_path: Path) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    assert preferences.get("tools/cue_encoding") == "utf-8"
    dialog = SettingsDialog("eac", settings=preferences)
    qtbot.addWidget(dialog)
    control = dialog.findChild(QComboBox, "cue_encoding")
    assert control is not None
    assert [control.itemText(i) for i in range(control.count())] == [
        "UTF-8",
        "UTF-8 with BOM",
        "ANSI, as EAC writes it",
    ]
    control.setCurrentIndex(2)
    dialog.accept()
    assert Preferences(preferences.path).get("tools/cue_encoding") == "ansi"
