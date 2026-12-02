"""Signature alignment survives disc damage and feeds per-track CRC reporting."""

import zlib
from dataclasses import replace
from pathlib import Path

import pytest
from support.ctdb import database, drive, pcm, track_checksums, verifier
from support.extraction_jobs import run_extraction, saved_manifest
from support.grids import all_pairs

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.ctdb.model import (
    CTDBComparisonOffset,
    CTDBPassResult,
    CTDBSnapshot,
    CTDBTrackResult,
)
from openaudiocopy.core.verification.ctdb.tracks import TrackCRCs, match_tracks
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.logfile import read_report


def shifted_audio(offset: int, *, signature_damage: bool = False) -> bytes:
    reference = pcm(83)
    if offset > 0:
        shifted = bytes(offset * 4) + reference[: -offset * 4]
    else:
        shifted = reference[-offset * 4 :] + bytes(-offset * 4)
    changed = bytearray(shifted)
    # Both words are within track 2. Only the second case changes a sampled
    # signature lane; the unchanged expected signatures come from shipped CIL.
    frame = 29400 if signature_damage else 30000
    changed[(frame + offset) * 4] ^= 1
    return bytes(changed)


@pytest.mark.parametrize(
    ("offset", "signature_damage", "mode"),
    all_pairs(
        [-4000, 4000],
        [False, True],
        [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.INDICES, OutputMode.RANGE],
    ),
)
def test_established_offset_verifies_clean_track_in_both_saved_passes(
    tmp_path: Path, offset: int, signature_damage: bool, mode: OutputMode
) -> None:
    data = database()
    source = VirtualDrive(
        drive().layout,
        MemoryPcm(shifted_audio(offset, signature_damage=signature_damage)),
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            use_ctdb=True,
            read_sectors=SectorCount(17),
        ),
        output_mode=mode,
        operation=ExtractionOperation.TEST_COPY,
        selection=SampleRange(
            SampleFramePosition(0), SampleFramePosition(data.disc.frames)
        )
        if mode == OutputMode.RANGE
        else None,
    )
    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        ctdb=CTDBSnapshot(data.disc, LookupStatus.AVAILABLE, "Fixture", data),
    )

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert {item.kind for item in result.ctdb} == {ReadPass.TEST, ReadPass.COPY}
    for item in result.ctdb:
        assert item.status == VerificationStatus.MISMATCH
        assert not item.matches  # Signature alignment is not whole-disc verification.
        assert item.comparison_offsets == (
            CTDBComparisonOffset(42, offset, int(signature_damage)),
        )
        clean, damaged = item.tracks
        assert clean.status == VerificationStatus.VERIFIED and clean.confidence == 9
        assert clean.matches[0].offset_frames == offset
        assert clean.matches[0].basis == "track_crc"
        assert damaged.status == VerificationStatus.MISMATCH and not damaged.matches
    assert result.log_path is not None and result.directory is not None
    text = read_report(result.log_path)
    # The plugin's table describes the copy; the test pass is a native note.
    assert text.count("  1   | (9/9) Accurately ripped") == 1
    assert text.count("  2   | (0/9) No match") == 1
    assert "Track  1: (9/9) Accurately ripped" in text
    assert "Track  2: (0/9) No match" in text
    saved = saved_manifest(result)["result"]["ctdb"]
    assert all(
        item["comparison_offsets"][0]["offset_frames"] == offset for item in saved
    )


def test_passes_keep_distinct_signature_alignment() -> None:
    checked = verifier(database(), (ReadPass.TEST, ReadPass.COPY))
    checked.update(ReadPass.TEST, 0, shifted_audio(4000), True)
    checked.update(ReadPass.COPY, 0, shifted_audio(-4000), True)
    checked.finish(CancellationToken())
    assert tuple(
        result.tracks[0].matches[0].offset_frames for result in checked.results()
    ) == (4000, -4000)


def test_known_offset_failure_still_uses_the_narrow_fallback() -> None:
    data = database()
    data = replace(
        data,
        entries=(
            replace(
                data.entries[0],
                crc32=data.entries[0].crc32 ^ 1,
                track_crcs=track_checksums(pcm(83), data.disc, 17),
            ),
        ),
    )
    checked = verifier(data)
    checked.update(ReadPass.COPY, 0, pcm(83), True)
    checked.finish(CancellationToken())
    result = checked.results()[0]
    assert result.comparison_offsets == (CTDBComparisonOffset(42, 0, 0),)
    assert all(track.matches[0].offset_frames == 17 for track in result.tracks)


@pytest.mark.parametrize("offset,missing", [(4000, 15000), (-4000, 2100)])
def test_missing_samples_outside_fallback_window_invalidate_known_offset(
    offset: int,
    missing: int,
) -> None:
    data = database()
    audio = shifted_audio(offset)
    observed = TrackCRCs(data.disc)
    observed.update(0, audio[: missing * 4], observed=True)
    observed.update(missing, audio[missing * 4 : (missing + 1) * 4], observed=False)
    observed.update(missing + 1, audio[(missing + 1) * 4 :], observed=True)
    result = CTDBPassResult(
        kind=ReadPass.COPY,
        status=VerificationStatus.MISMATCH,
        detail="Fixture",
        tracks=tuple(CTDBTrackResult(n, VerificationStatus.NOT_RUN) for n in (1, 2)),
        comparison_offsets=(CTDBComparisonOffset(42, offset, 0),),
    )
    result = match_tracks(observed, data, result, CancellationToken())
    assert result.tracks[0].status == VerificationStatus.INCOMPLETE
    assert not result.tracks[0].matches


def test_ambiguous_signature_does_not_choose_an_arbitrary_comparison_offset() -> None:
    data = database()
    silence = bytes(data.disc.frames * 4)
    expected_crc = zlib.crc32(silence[5880 * 4 : data.disc.window_end * 4])
    data = replace(
        data,
        entries=(
            replace(
                data.entries[0],
                syndrome=(0,) * 16,
                crc32=expected_crc ^ 1,
                track_crcs=track_checksums(silence, data.disc),
            ),
        ),
    )
    checked = verifier(data)
    checked.update(ReadPass.COPY, 0, silence, True)
    checked.finish(CancellationToken())
    result = checked.results()[0]
    assert result.comparison_offsets == (CTDBComparisonOffset(42, None, 0),)
    assert result.status == VerificationStatus.MISMATCH
    assert all(track.matches[0].offset_frames is None for track in result.tracks)


def test_known_offset_with_zero_confidence_never_verifies_the_track() -> None:
    data = database()
    data = replace(data, entries=(replace(data.entries[0], confidence=0),))
    checked = verifier(data)
    checked.update(ReadPass.COPY, 0, shifted_audio(4000), True)
    checked.finish(CancellationToken())
    track = checked.results()[0].tracks[0]
    assert track.status == VerificationStatus.INCOMPLETE
    assert not track.matches


def test_wider_crc_retention_does_not_expand_the_fallback_search() -> None:
    data = database()
    audio = TrackCRCs(data.disc)
    audio.update(0, shifted_audio(4000), observed=True)
    assert audio.crc(0, 4000) == data.entries[0].track_crcs[0]
    result = CTDBPassResult(
        kind=ReadPass.COPY,
        status=VerificationStatus.MISMATCH,
        detail="No established signature alignment",
        tracks=tuple(
            CTDBTrackResult(number, VerificationStatus.NOT_RUN) for number in (1, 2)
        ),
    )
    result = match_tracks(audio, data, result, CancellationToken())
    assert result.tracks[0].status == VerificationStatus.MISMATCH
    assert not result.tracks[0].matches
