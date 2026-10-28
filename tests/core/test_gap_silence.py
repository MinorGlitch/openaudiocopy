"""Independent PCM expectations for gap analysis, including unobserved silence."""

import struct
from dataclasses import replace

import pytest

from openaudiocopy.application.gaps import analyze_drive_gaps
from openaudiocopy.core.analysis.gaps import GapProgress, GapStatus, analyze_gaps
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex, TrackKind
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.pcm.silence import SilenceMeter
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.playback.disc import DiscSource


def region(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


def gap_drive(*, faults: tuple[ReadFault, ...] = ()) -> VirtualDrive:
    layout = DiscLayout(
        "gap-test",
        (
            DiscTrack(
                1,
                SectorAddress(2),
                SectorAddress(5),
                indices=(TrackIndex(0, SectorAddress(0)),),
            ),
            DiscTrack(
                2,
                SectorAddress(5),
                SectorAddress(8),
                indices=(TrackIndex(0, SectorAddress(4)),),
            ),
            DiscTrack(3, SectorAddress(8), SectorAddress(10)),
        ),
        SectorAddress(10),
    )
    data = bytearray(10 * 2352)
    # Only right-channel audio, including the last frame of a one-sector gap.
    struct.pack_into("<hh", data, (5 * 588 - 1) * 4, 0, -32768)
    return VirtualDrive(layout, MemoryPcm(bytes(data)), faults=faults)


@pytest.mark.parametrize("chunk", [1, 2, 5])
def test_exact_stereo_zero_and_full_scale_measurement(chunk: int) -> None:
    frames = [(0, 0), (1, 0), (0, -1), (0, -32768), (0, 0)]
    meter = SilenceMeter(region(100, 105))
    for start in range(0, len(frames), chunk):
        pcm = b"".join(
            struct.pack("<hh", *frame) for frame in frames[start : start + chunk]
        )
        meter.update(PcmBlock(SampleFramePosition(100 + start), pcm, observed=True))

    result = meter.measurement()
    assert result.complete and result.observed_frames == 5
    assert result.silent_frames == 2 and result.silence_percent == 40
    assert result.peak == 32768
    assert result.first_sound == 101 and result.last_sound == 103


def test_padding_and_partial_reads_never_establish_silence() -> None:
    meter = SilenceMeter(region(0, 4))
    meter.update(PcmBlock(SampleFramePosition(0), bytes(8), observed=False))
    assert meter.measurement().silence_percent is None
    meter.update(PcmBlock(SampleFramePosition(2), bytes(4), observed=True))
    result = meter.measurement()
    assert not result.complete and result.observed_frames == result.silent_frames == 1


@pytest.mark.parametrize(
    "block",
    [
        PcmBlock(SampleFramePosition(1), b"1234", True),
        PcmBlock(SampleFramePosition(0), b"123", True),
        PcmBlock(SampleFramePosition(0), bytes(20), True),
    ],
)
def test_meter_rejects_misaligned_or_noncontiguous_input(block: PcmBlock) -> None:
    with pytest.raises(ValueError):
        SilenceMeter(region(0, 4)).update(block)


@pytest.mark.parametrize("size", [1, 2, 20, 1024])
def test_all_gaps_exact_boundaries_last_sector_and_no_geometry_changes(
    size: int,
) -> None:
    drive = gap_drive()
    original = drive.layout
    updates: list[GapProgress] = []
    with drive.open(original.media_id) as session:
        results = analyze_gaps(
            session,
            drive.info,
            CancellationToken(),
            block_sectors=SectorCount(size),
            progress=updates.append,
        )
    assert drive.layout is original
    assert [r.status for r in results] == [
        GapStatus.SILENT,
        GapStatus.SOUND,
        GapStatus.EMPTY,
    ]
    first, second, third = results
    assert first.extent == region(0, 1176)
    assert second.extent == region(2352, 2940)
    assert third.extent == region(4704, 4704)
    assert second.measurement is not None
    assert second.measurement.silent_frames == 587
    assert second.measurement.peak == 32768
    assert second.measurement.last_sound == 2939
    assert {u.track_number for u in updates} == {1, 2, 3}


def test_unknown_gaps_do_not_become_no_gap_and_data_is_excluded() -> None:
    base = gap_drive()
    layout = replace(
        base.layout,
        tracks=(
            replace(base.layout.tracks[0], indices=(), pregap_known=False),
            base.layout.tracks[1],
            replace(base.layout.tracks[2], kind=TrackKind.DATA),
        ),
    )
    drive = VirtualDrive(layout, MemoryPcm(bytes(10 * 2352)))
    result = analyze_drive_gaps(drive, CancellationToken())
    assert len(result.gaps) == 2
    assert result.gaps[0].status == GapStatus.INCONCLUSIVE
    assert result.gaps[0].extent is None
    assert result.gaps[1].status == GapStatus.SILENT


def test_negative_correction_is_incomplete_and_audition_does_not_invent_audio() -> None:
    drive = gap_drive()
    correction = SampleFrameOffset(-47)
    result = analyze_drive_gaps(drive, CancellationToken(), correction=correction)
    assert result.correction == -47
    gap = result.gaps[0]
    assert gap.status == GapStatus.INCONCLUSIVE
    assert gap.measurement is not None
    assert gap.measurement.observed_frames == 1176 - 47
    with pytest.raises(DeviceError, match="unavailable"):
        DiscSource(drive, correction).stream(
            (region(0, 1176),), CancellationToken(), lambda _: None
        )


def test_positive_correction_uses_same_exact_audio_for_analysis_and_audition() -> None:
    drive = gap_drive()
    correction = SampleFrameOffset(1)
    result = analyze_drive_gaps(drive, CancellationToken(), correction=correction)
    gap = result.gaps[1]
    assert gap.measurement is not None and gap.extent is not None
    assert gap.measurement.last_sound == 2938
    pcm = bytearray()
    DiscSource(drive, correction).stream((gap.extent,), CancellationToken(), pcm.extend)
    expected = bytearray(2352)
    struct.pack_into("<hh", expected, 586 * 4, 0, -32768)
    assert pcm == expected


@pytest.mark.parametrize("fault", [FaultKind.READ_ERROR, FaultKind.SHORT_READ])
def test_unreadable_gap_is_inconclusive_and_later_gaps_still_run(
    fault: FaultKind,
) -> None:
    drive = gap_drive(faults=(ReadFault(1, fault),))
    result = analyze_drive_gaps(drive, CancellationToken())
    assert result.gaps[0].status == GapStatus.INCONCLUSIVE
    assert result.gaps[0].reason
    assert result.gaps[1].status == GapStatus.SOUND


def test_secure_reads_recover_transient_error_through_existing_reader() -> None:
    drive = gap_drive(faults=(ReadFault(1, FaultKind.READ_ERROR),))
    result = analyze_drive_gaps(
        drive,
        CancellationToken(),
        secure=SecureSettings(align_reads=False, bypass_cache=False),
    )
    assert result.gaps[0].status == GapStatus.SILENT
    assert result.gaps[1].status == GapStatus.SOUND


def test_cancellation_and_disc_change_propagate_without_returning_results() -> None:
    drive = gap_drive()
    token = CancellationToken()
    with pytest.raises(JobCancelled):
        analyze_drive_gaps(drive, token, progress=lambda _: token.cancel())
    # Ownership was released even after cancellation.
    with drive.open(drive.layout.media_id):
        pass
    changed = gap_drive(faults=(ReadFault(1, FaultKind.MEDIA_CHANGE),))
    with pytest.raises(DeviceError) as error:
        analyze_drive_gaps(changed, CancellationToken())
    assert error.value.code == DeviceErrorCode.MEDIA_CHANGED


def test_final_hardware_media_check_discards_completed_analysis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hardware.fakes import FakeBackend

    from openaudiocopy.devices.hardware.service import HardwareService

    backend = FakeBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    def changed(*_args: object, **_kwargs: object) -> tuple[()]:
        backend.snapshot = replace(backend.snapshot, generation="different-disc")
        return ()

    monkeypatch.setattr("openaudiocopy.application.gaps.analyze_gaps", changed)
    with pytest.raises(DeviceError) as error:
        analyze_drive_gaps(drive, token)
    assert error.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert all(c.closed for c in backend.connections)
