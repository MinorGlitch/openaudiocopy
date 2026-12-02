"""EAC-format log lines for each virtual-disc condition that EAC reports.

Every rip runs in the virtual workspace, with its simulated drive and closed
services, through the application's task catalog. Expected lines follow EAC
1.8's labels; facts EAC has no line for belong to the OpenAudioCopy section.
"""

from pathlib import Path

import pytest
from support.extraction_jobs import saved_manifest
from support.virtual_rips import VirtualRip, virtual_rip

from openaudiocopy.core.jobs.model import JobPhase, TrackStatus
from openaudiocopy.core.models.encoding import FlacSettings, OutputPreset
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.outputs import publication
from openaudiocopy.outputs.logfile import read_report

ALBUM = album_by_key("quick")
TRACKS = len(ALBUM.layout.tracks)
NATIVE = "\n---- OpenAudioCopy\n"


def _log(rip: VirtualRip) -> str:
    assert rip.result.phase == JobPhase.COMPLETED, rip.result.failure
    assert rip.result.log_path is not None
    return read_report(rip.result.log_path)


def _block(log: str, number: int) -> str:
    """One track's block of the EAC body."""
    start = log.index(f"\nTrack {number:2d}\n")
    end = log.find("\nTrack ", start + 1)
    if end < 0:
        end = log.index("\nEnd of status report")
    return log[start:end]


def test_file_write_error_is_reported_in_its_block_and_the_rip_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = publication.place

    def fail_second(staged: Path, destination: Path) -> None:
        if destination.name.startswith("02"):
            raise OSError("Simulated full disk")
        original(staged, destination)

    monkeypatch.setattr(publication, "place", fail_second)
    rip = virtual_rip(tmp_path, ALBUM, Scenario.CLEAN)
    log = _log(rip)

    # A write error alone keeps "Copy OK", as in EAC, but the report has errors.
    second = _block(log, 2)
    assert "     File write error\n" in second
    assert second.rstrip().endswith("     Copy OK")
    assert "File write error" not in _block(log, 3)
    assert "There were errors" in log
    assert "Output not published: 02 - Track 02.wav" in log.split(NATIVE)[1]

    # The failed file is never published; every other track is.
    statuses = [track.status for track in rip.result.tracks]
    assert statuses[1] == TrackStatus.FAILED
    assert statuses.count(TrackStatus.WRITTEN) == TRACKS - 1
    names = sorted(path.name[:2] for path in rip.plan.output_directory.glob("*.wav"))
    assert "02" not in names and len(names) == TRACKS - 1
    errors = saved_manifest(rip.result)["result"]["output_errors"]
    assert [error["path"] for error in errors] == ["02 - Track 02.wav"]


def test_suspicious_positions_finish_the_track_with_errors(tmp_path: Path) -> None:
    log = _log(virtual_rip(tmp_path, ALBUM, Scenario.DENSE_ERRORS))
    first = _block(log, 1)

    assert "     Suspicious position 0:00:00" in first
    assert first.rstrip().endswith("     Copy finished")
    assert "     Copy OK" in _block(log, 2)
    assert "\nThere were errors\n" in log


def test_lost_position_is_a_timing_problem(tmp_path: Path) -> None:
    log = _log(virtual_rip(tmp_path, ALBUM, Scenario.LOST_POSITION))
    first = _block(log, 1)

    assert "     Timing problem 0:00:00 - 0:00:01\n\n" in first
    assert "Suspicious position" not in first
    assert first.rstrip().endswith("     Copy finished")


def test_absent_disc_is_not_present_in_either_database(tmp_path: Path) -> None:
    log = _log(virtual_rip(tmp_path, ALBUM, Scenario.ABSENT))
    body = log.split(NATIVE)[0]

    assert body.count("     Track not present in AccurateRip database\n") == TRACKS
    assert "\n\nNone of the tracks are present in the AccurateRip database\n" in body
    assert "\nNo errors occurred\n" in body
    assert "] disk not present in database\n" in body
    assert "Track | CTDB Status" not in body


def test_unavailable_services_leave_no_accuraterip_lines(tmp_path: Path) -> None:
    log = _log(virtual_rip(tmp_path, ALBUM, Scenario.UNAVAILABLE))
    body, native = log.split(NATIVE)

    assert "AccurateRip" not in body
    assert "] database access error: " in body
    assert native.count("AccurateRip: Unavailable: ") == TRACKS
    assert f"{TRACKS:2d} track(s) with unavailable AccurateRip results" in native


def test_unconfirmed_record_is_not_present_with_count_lines(tmp_path: Path) -> None:
    log = _log(virtual_rip(tmp_path, ALBUM, Scenario.ACCURATERIP_UNCONFIRMED))
    body, native = log.split(NATIVE)

    assert "     Track not present in AccurateRip database" in _block(body, 3)
    assert (
        f"\n\n{TRACKS - 1:2d} track(s) accurately ripped\n"
        " 1 track(s) not present in the AccurateRip database\n"
        "\nSome tracks could not be verified as accurate\n"
    ) in body
    assert "AccurateRip: matching checksum has zero reported confirmations" in native


def test_accuraterip_mismatch_is_one_line_and_not_an_error(tmp_path: Path) -> None:
    log = _log(virtual_rip(tmp_path, ALBUM, Scenario.ACCURATERIP_MISMATCH))
    body = log.split(NATIVE)[0]
    lines = [line for line in _block(body, 1).splitlines() if "AccurateRip" in line]

    assert len(lines) == 1
    assert lines[0].startswith("     Cannot be verified as accurate (confidence ")
    assert "], AccurateRip returned [" in lines[0]
    assert lines[0].endswith("]  (AR v2)")
    assert (
        "\n\nNo tracks could be verified as accurate\n"
        "You may have a different pressing from the one(s) in the database\n"
        "\nNo errors occurred\n"
    ) in body


def test_partial_selection_has_no_ctdb_section(tmp_path: Path) -> None:
    log = _log(virtual_rip(tmp_path, ALBUM, Scenario.CLEAN, tracks=(1, 2)))
    body, native = log.split(NATIVE)

    assert "---- CUETools DB" not in body
    assert "CUETools DB copy pass\n     Result: Incomplete" in native


def test_burst_copy_writes_eac_burst_block_without_quality(tmp_path: Path) -> None:
    log = _log(
        virtual_rip(tmp_path, ALBUM, Scenario.CLEAN, read_mode=ReadMode.SEQUENTIAL)
    )

    assert "\n\nRead mode : Burst\n\nRead offset correction" in log
    assert "Track quality" not in log
    assert log.count("     Copy OK\n") == TRACKS


def test_each_output_preset_has_its_own_log(tmp_path: Path) -> None:
    best = OutputPreset(
        identifier="flac-best", name="FLAC best", settings=FlacSettings(compression=8)
    )
    rip = virtual_rip(tmp_path, ALBUM, Scenario.CLEAN, encodings=(OutputPreset(), best))
    album_log = _log(rip)
    assert [log.preset for log in rip.result.preset_logs] == ["flac-best"]
    preset_path = rip.result.preset_logs[0].path
    assert (
        preset_path == rip.plan.output_directory / "flac-best" / rip.plan.log_filename
    )
    preset_log = read_report(preset_path)

    # Each log names only its own preset's files.
    assert "     Filename flac/01 - Track 01.flac\n" in album_log
    assert "flac-best/" not in album_log.split(NATIVE)[0]
    assert "     Filename flac-best/01 - Track 01.flac\n" in preset_log
    assert "     Filename flac/" not in preset_log

    # Otherwise the logs report the same rip.
    def facts(log: str) -> list[str]:
        body = log.split(NATIVE)[0]
        return [
            line
            for line in body.splitlines()[4:]
            if "Filename" not in line and "command line" not in line
        ]

    assert facts(album_log) == facts(preset_log)
    logs = saved_manifest(rip.result)["result"]["logs"]
    assert [log["output"] for log in logs] == ["flac", "flac-best"]
