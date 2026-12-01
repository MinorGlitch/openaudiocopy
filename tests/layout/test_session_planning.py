"""Session endpoints, mixed-mode safety and AccurateRip identity stay distinct."""

import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.extraction_jobs import run_extraction

from openaudiocopy.application.calibration import measure_offset
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import (
    DiscLayout,
    DiscSession,
    DiscTrack,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.units import SampleFrameCount, SectorAddress
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.audio import track_audio_ranges
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.disc import (
    disc_id,
    verification_unavailable_reason,
)
from openaudiocopy.core.verification.accuraterip.records import parse_database
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.devices.virtual import GeneratedPcm, MemoryPcm, VirtualDrive
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import Request, Response
from openaudiocopy.external.resources import FetchMode, ResourceClient


def track(number: int, start: int, end: int, *, data: bool = False) -> DiscTrack:
    return DiscTrack(
        number,
        SectorAddress(start),
        SectorAddress(end),
        TrackKind.DATA if data else TrackKind.AUDIO,
    )


def cd_extra(*, audio_end: int = 30000) -> DiscLayout:
    return DiscLayout(
        "cd-extra",
        (
            track(1, 0, 10000),
            track(2, 10000, audio_end),
            track(3, 41400, 50000, data=True),
        ),
        SectorAddress(50000),
        (
            DiscSession(1, 1, 2, SectorAddress(audio_end)),
            DiscSession(2, 3, 3, SectorAddress(50000)),
        ),
    )


def test_cd_extra_keeps_full_disc_id_but_ends_audio_at_first_session() -> None:
    layout = cd_extra()
    assert disc_id(layout).filename == "dBAR-002-0000ea60-00029811-19029a03.bin"
    assert verification_unavailable_reason(layout) is None
    for policy in GapPolicy:
        spans = track_audio_ranges(layout, layout.tracks[1], policy)
        assert spans.verification.start == spans.output.start == 10000 * 588
        assert spans.verification.end == spans.output.end == 30000 * 588
        assert (spans.available.start, spans.available.end) == (0, 30000 * 588)


def test_observed_nonstandard_session_end_is_not_replaced_by_11400() -> None:
    layout = cd_extra(audio_end=29999)
    reason = verification_unavailable_reason(layout)
    assert reason is not None and "observed audio-session lead-out" in reason
    assert track_audio_ranges(layout, layout.tracks[1]).verification.end == 29999 * 588
    assert disc_id(layout) == disc_id(cd_extra())


def test_leading_data_preserves_dense_audio_ordinals_and_full_cddb() -> None:
    layout = DiscLayout(
        "leading-data",
        (track(1, 0, 10000, data=True), track(2, 10000, 20000), track(3, 20000, 30000)),
        SectorAddress(30000),
    )
    identity = disc_id(layout)
    assert (identity.tracks, identity.id1, identity.id2, identity.cddb) == (
        2,
        60000,
        140000,
        0x1B019003,
    )
    assert verification_unavailable_reason(layout) is None


@pytest.mark.parametrize("policy", list(GapPolicy))
def test_same_session_data_pregap_is_never_audio_output(policy: GapPolicy) -> None:
    data = replace(
        track(2, 10, 12, data=True), indices=(TrackIndex(0, SectorAddress(8)),)
    )
    layout = DiscLayout("data-pregap", (track(1, 0, 10), data), SectorAddress(12))
    spans = track_audio_ranges(layout, layout.tracks[0], policy)
    assert spans.output.end == spans.available.end == 8 * 588
    assert spans.verification.end == 10 * 588
    assert verification_unavailable_reason(layout) is not None


@pytest.mark.parametrize("policy", list(GapPolicy))
def test_unknown_data_pregap_requires_discovery_only_for_preceding_audio(
    tmp_path: Path, policy: GapPolicy
) -> None:
    layout = DiscLayout(
        "unknown-data-pregap",
        (
            track(1, 0, 4),
            track(2, 4, 8),
            replace(track(3, 8, 10, data=True), pregap_known=False),
        ),
        SectorAddress(10),
    )
    drive = VirtualDrive(layout, GeneratedPcm())
    settings = ExtractionSettings(gap_policy=policy)
    plan = make_plan(drive.info, layout, [1], {}, tmp_path, settings)
    assert plan.tracks[0].audio.output.end == 4 * 588
    with pytest.raises(ValueError, match="Track 03 pregap"):
        make_plan(drive.info, layout, [2], {}, tmp_path, settings)


def test_gap_requirements_follow_selected_output_not_unrelated_tracks(
    tmp_path: Path,
) -> None:
    tracks = (
        replace(track(1, 0, 4), pregap_known=False),
        replace(track(2, 4, 8), pregap_known=False),
        track(3, 8, 12),
    )
    layout = DiscLayout("partial-gaps", tracks, SectorAddress(12))
    drive = VirtualDrive(layout, GeneratedPcm())
    for policy in GapPolicy:
        make_plan(
            drive.info,
            layout,
            [3],
            {},
            tmp_path,
            ExtractionSettings(gap_policy=policy),
        )
    # Omitting track 2's own pregap does not require knowing its start.
    make_plan(
        drive.info,
        layout,
        [2],
        {},
        tmp_path,
        ExtractionSettings(gap_policy=GapPolicy.LEAVE_OUT),
    )
    with pytest.raises(ValueError, match="Track 02 pregap"):
        track_audio_ranges(layout, tracks[1], GapPolicy.NEXT)
    with pytest.raises(ValueError, match="Track 02 pregap"):
        track_audio_ranges(layout, tracks[0], GapPolicy.LEAVE_OUT)
    assert track_audio_ranges(layout, tracks[0]).output.end == 4 * 588


class NoRequests:
    def send(self, request: Request, cancel: CancellationToken) -> Response:
        raise AssertionError("Unsupported layout must not query AccurateRip")


@pytest.mark.parametrize(
    ("sectors_per_track", "expected_ids"),
    [
        (10, (11434, 34293, 0x0E009803)),
        (12, (11440, 34309, 0x0E009803)),
    ],
)
def test_cd_extra_job_uses_audio_session_checksums_and_final_disc_lookup(
    tmp_path: Path,
    sectors_per_track: int,
    expected_ids: tuple[int, int, int],
) -> None:
    audio_end = 2 * sectors_per_track
    data_start = audio_end + 11400
    disc_end = data_start + 4
    layout = DiscLayout(
        "small-cd-extra",
        (
            track(1, 0, sectors_per_track),
            track(2, sectors_per_track, audio_end),
            track(3, data_start, disc_end, data=True),
        ),
        SectorAddress(disc_end),
        (
            DiscSession(1, 1, 2, SectorAddress(audio_end)),
            DiscSession(2, 3, 3, SectorAddress(disc_end)),
        ),
    )
    identity = disc_id(layout)
    assert (identity.id1, identity.id2, identity.cddb) == expected_ids
    # Every stereo frame is the literal DWORD 1. Independent sums include
    # first-track weights from 2940 and omit the last track's final 2940 frames.
    frames = sectors_per_track * 588
    expected = (sum(range(2940, frames + 1)), sum(range(1, frames - 2940 + 1)))
    body = struct.pack("<BIII", 2, *expected_ids)
    body += b"".join(struct.pack("<BII", 8, checksum, 0) for checksum in expected)
    requests: list[str] = []

    class FixtureResponse:
        def send(self, request: Request, cancel: CancellationToken) -> Response:
            requests.append(request.url)
            return Response(200, body)

    drive = VirtualDrive(
        layout, MemoryPcm(bytes.fromhex("01000000") * (audio_end * 588))
    )
    plan = make_plan(drive.info, layout, [1, 2], {}, tmp_path)
    assert plan.tracks[-1].audio.verification.end == audio_end * 588
    assert plan.tracks[-1].audio.available.end == audio_end * 588
    provider = AccurateRipProvider(
        ResourceClient(FixtureResponse(), ResponseCache(tmp_path / "responses.sqlite3"))
    )
    result = run_extraction(
        plan,
        drive,
        CancellationToken(),
        lambda _: None,
        provider=provider,
        mode=FetchMode.ONLINE,
    )
    assert result.phase == JobPhase.COMPLETED
    assert len(requests) == 1 and requests[0].endswith(identity.filename)
    for item, checksum in zip(result.tracks, expected, strict=True):
        assert item.output is not None and not item.missing_ranges
        assert item.accuraterip.status == VerificationStatus.VERIFIED
        assert [
            (match.version, match.checksum) for match in item.accuraterip.matches
        ] == [
            (1, checksum),
            (2, checksum),
        ]
        with wave.open(str(item.output), "rb") as output:
            assert output.getnframes() == frames


@pytest.mark.parametrize("policy", list(GapPolicy))
def test_multiple_audio_sessions_extract_without_hole_or_online_lookup(
    tmp_path: Path, policy: GapPolicy
) -> None:
    layout = DiscLayout(
        "separate-sessions",
        (
            track(1, 0, 4),
            replace(track(2, 12, 16), indices=(TrackIndex(0, SectorAddress(10)),)),
        ),
        SectorAddress(16),
        (
            DiscSession(1, 1, 1, SectorAddress(4)),
            DiscSession(2, 2, 2, SectorAddress(16)),
        ),
    )
    source = bytes.fromhex("11223344") * (16 * 588)
    drive = VirtualDrive(layout, MemoryPcm(source))
    plan = make_plan(
        drive.info,
        layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            gap_policy=policy, missing_samples=MissingSamples.PAD_SILENCE
        ),
    )
    assert plan.tracks[0].audio.available.end == 4 * 588
    assert plan.tracks[1].audio.available.start == 10 * 588
    assert plan.tracks[0].audio.verification.end == 4 * 588
    provider = AccurateRipProvider(
        ResourceClient(NoRequests(), ResponseCache(tmp_path / "responses.sqlite3"))
    )
    result = run_extraction(
        plan,
        drive,
        CancellationToken(),
        lambda _: None,
        provider=provider,
        mode=FetchMode.ONLINE,
    )
    assert result.phase == JobPhase.COMPLETED
    for item, expected_sectors in zip(
        result.tracks, (4, 6 if policy == GapPolicy.NEXT else 4), strict=True
    ):
        assert item.output is not None and not item.missing_ranges
        with wave.open(str(item.output), "rb") as output:
            assert output.getnframes() == expected_sectors * 588
            assert (
                output.readframes(output.getnframes())
                == source[: expected_sectors * 2352]
            )
        assert item.accuraterip.status == VerificationStatus.UNAVAILABLE
        assert "multiple sessions" in item.accuraterip.detail


def test_unsupported_layout_cannot_use_supplied_offline_data_or_calibration(
    tmp_path: Path,
) -> None:
    layout = DiscLayout(
        "trailing-data",
        (track(1, 0, 10), track(2, 10, 12, data=True)),
        SectorAddress(12),
    )
    verifier = AccurateRipVerifier(layout, tmp_path / "missing.bin", enabled=True)
    assert verifier.accumulator(layout.tracks[0], SampleFrameCount(10 * 588)) is None
    assert (
        verifier.verify(layout.tracks[0], None).status == VerificationStatus.UNAVAILABLE
    )
    drive = VirtualDrive(layout, GeneratedPcm())
    with pytest.raises(ValueError, match="mixed-mode"):
        measure_offset(drive, parse_database(b"", disc_id(layout)), CancellationToken())


def test_interleaved_audio_data_has_no_verified_checksum_convention() -> None:
    layout = DiscLayout(
        "interleaved",
        (track(1, 0, 4), track(2, 4, 8, data=True), track(3, 8, 12)),
        SectorAddress(12),
    )
    reason = verification_unavailable_reason(layout)
    assert reason is not None and "interleaved" in reason
