"""Read bounded calibration windows, then apply the portable offset algorithm."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, DeviceError, DeviceErrorCode
from openaudiocopy.core.extraction.samples import read_samples
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.planning.audio import track_audio_ranges
from openaudiocopy.core.verification.accuraterip.disc import (
    disc_id,
    verification_unavailable_reason,
)
from openaudiocopy.core.verification.accuraterip.offset import (
    PROBE_SECTOR,
    SEARCH_RADIUS,
    WINDOW_FRAMES,
    CalibrationResult,
    TrackOffsetCandidates,
    track_candidates,
)
from openaudiocopy.core.verification.accuraterip.records import AccurateRipDatabase


def measure_offset(
    drive: AudioDrive,
    database: AccurateRipDatabase,
    cancel: CancellationToken,
    *,
    secure: SecureSettings | None = None,
    progress: Callable[[str], None] | None = None,
) -> CalibrationResult:
    layout = drive.layout
    if reason := verification_unavailable_reason(layout):
        raise ValueError(reason)
    identity = disc_id(layout)
    if database.disc != identity:
        raise ValueError("Calibration database belongs to another disc")
    tracks = tuple(track for track in layout.tracks if track.kind == TrackKind.AUDIO)
    track_offsets = []
    with drive.open(layout.media_id, cancel=cancel) as session:
        if session.layout != layout:
            raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "Calibration disc changed")
        for ordinal, track in enumerate(tracks, 1):
            cancel.check()
            # As in EAC, a record's confidence does not keep it out of the
            # search; only a zero checksum, which identifies nothing, does.
            expected = frozenset(
                item.offset_checksum
                for item in database.tracks[ordinal - 1]
                if item.offset_checksum != 0
            )
            if not expected:
                continue
            ranges = track_audio_ranges(layout, track)
            center = (track.start + PROBE_SECTOR) * WINDOW_FRAMES
            requested = SampleRange(
                SampleFramePosition(center - SEARCH_RADIUS),
                SampleFramePosition(center + WINDOW_FRAMES + SEARCH_RADIUS),
            )
            if (
                requested.start < ranges.verification.start
                or requested.end > ranges.verification.end
            ):
                continue
            if progress is not None:
                progress(f"Calibrating with track {track.number:02d}")
            reader = session
            secure_reader = None
            if secure is not None and drive.info.supports_fresh_reads:
                secure_reader = SecureReader(
                    session, drive.info, ranges.available, secure
                )
                reader = secure_reader
            pcm = b"".join(
                block.pcm
                for block in read_samples(
                    reader,
                    requested,
                    ranges.available,
                    layout.media_id,
                    SectorCount(min(8, drive.info.max_read_sectors)),
                    cancel,
                )
            )
            if secure_reader is not None and secure_reader.report.suspicious_ranges:
                # Audio the drive could not confirm cannot identify an offset.
                continue
            track_offsets.append(
                TrackOffsetCandidates(
                    track.number, track_candidates(pcm, expected, cancel)
                )
            )
        cancel.check()
    return CalibrationResult(
        identity.filename, layout.toc_hash, database.source_sha256, tuple(track_offsets)
    )
