"""One immutable database snapshot per extraction job."""

from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFrameCount,
    SampleFrameOffset,
)
from openaudiocopy.core.models.verification import (
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.core.pcm.accuraterip import AccurateRipChecksums, AccurateRipDigest

from .disc import disc_id, verification_unavailable_reason
from .matching import calculated_checksums, match_track
from .pressings import PressingChecksums
from .records import AccurateRipDatabase, read_database
from .snapshot import AccurateRipSnapshot, LookupStatus


class AccurateRipVerifier:
    def __init__(
        self,
        layout: DiscLayout,
        path: Path | None,
        *,
        enabled: bool,
        snapshot: AccurateRipSnapshot | None = None,
    ) -> None:
        self._audio = tuple(
            track for track in layout.tracks if track.kind == TrackKind.AUDIO
        )
        unavailable_reason = (
            verification_unavailable_reason(layout) if enabled else None
        )
        self._enabled = enabled and unavailable_reason is None
        self._database: AccurateRipDatabase | None = None
        self._unavailable = VerificationResult()
        self._source_detail = ""

        if not enabled:
            self._unavailable = VerificationResult(
                detail="AccurateRip is disabled for this extraction"
            )
        elif unavailable_reason is not None:
            self._unavailable = VerificationResult(
                VerificationStatus.UNAVAILABLE, unavailable_reason
            )
        elif snapshot is not None:
            if path is not None or (
                snapshot.disc is not None and snapshot.disc != disc_id(layout)
            ):
                raise ValueError("Conflicting or wrong-disc verification inputs")
            self._database = snapshot.database
            self._source_detail = snapshot.detail
            self._unavailable = VerificationResult(
                VerificationStatus.ABSENT
                if snapshot.status == LookupStatus.ABSENT
                else VerificationStatus.UNAVAILABLE,
                snapshot.detail,
                disc_id=snapshot.disc.filename if snapshot.disc is not None else None,
            )
        elif path is not None:
            try:
                self._database = read_database(path, disc_id(layout))
            except (ValueError, OSError) as error:
                self._unavailable = VerificationResult(
                    VerificationStatus.INCOMPLETE,
                    f"Offline AccurateRip data unavailable: {error}",
                )

    def accumulator(
        self,
        track: DiscTrack,
        track_frames: SampleFrameCount,
    ) -> AccurateRipChecksums | None:
        if not self._enabled:
            return None

        return AccurateRipChecksums(
            track_frames,
            first=track == self._audio[0],
            last=track == self._audio[-1],
        )

    def pressing_accumulator(
        self, track: DiscTrack, track_frames: SampleFrameCount
    ) -> PressingChecksums | None:
        if self._database is None:
            return None

        records = self._database.tracks[self._audio.index(track)]
        if not any(
            record.confidence > 0 and record.checksum != 0 for record in records
        ):
            return None

        checksum = self.accumulator(track, track_frames)
        if checksum is None or not checksum.window.frames:
            return None

        start = track.start * FRAMES_PER_SECTOR
        return PressingChecksums(
            track_start=start,
            window=checksum.window.shifted(SampleFrameOffset(start)),
        )

    def verify(
        self,
        track: DiscTrack,
        checksum: AccurateRipDigest | None,
        *,
        pressings: PressingChecksums | None = None,
        cancel: CancellationToken | None = None,
    ) -> VerificationResult:
        result = self._verify_fixed(track, checksum)
        if pressings is not None and self._database is not None:
            records = self._database.tracks[self._audio.index(track)]
            result = replace(
                result,
                pressings=pressings.match(records, cancel or CancellationToken()),
            )
        return result

    def _verify_fixed(
        self, track: DiscTrack, checksum: AccurateRipDigest | None
    ) -> VerificationResult:
        requested = (
            self._database is not None
            or self._unavailable.status != VerificationStatus.NOT_RUN
        )
        if self._enabled and requested and (checksum is None or not checksum.complete):
            return VerificationResult(
                VerificationStatus.INCOMPLETE,
                "The AccurateRip checksum window is unavailable or incomplete. "
                + (self._source_detail or self._unavailable.detail),
                source_sha256=(
                    self._database.source_sha256 if self._database is not None else None
                ),
                disc_id=(
                    self._database.disc.filename
                    if self._database is not None
                    else self._unavailable.disc_id
                ),
                calculated=calculated_checksums(checksum) if checksum else (),
                coverage_complete=False,
            )
        if self._database is None:
            return replace(
                self._unavailable,
                calculated=calculated_checksums(checksum) if checksum else (),
                coverage_complete=checksum.complete if checksum else None,
            )

        assert checksum is not None

        result = match_track(self._database, self._audio.index(track) + 1, checksum)
        if self._source_detail:
            return replace(result, detail=f"{result.detail}. {self._source_detail}")
        return result
