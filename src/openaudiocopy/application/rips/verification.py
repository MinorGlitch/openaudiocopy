"""Stream saved audio through the same AccurateRip and CTDB calculations."""

from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    FRAMES_PER_SECTOR,
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.core.verification.accuraterip.snapshot import AccurateRipSnapshot
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.disc import STRIDE_FRAMES, disc_geometry
from openaudiocopy.core.verification.ctdb.matching import match_disc
from openaudiocopy.core.verification.ctdb.model import (
    CTDBResult,
    CTDBSnapshot,
    CTDBTrackResult,
)
from openaudiocopy.core.verification.ctdb.tracks import TrackCRCs, match_tracks
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode

from .model import Progress, RipCheck, RipPlan, RipResult, TrackVerification
from .prepare import validate_sources


def _read_tracks(
    plan: RipPlan,
    ar: AccurateRipVerifier,
    audio: CTDBAccumulator | None,
    track_crcs: TrackCRCs | None,
    cancel: CancellationToken,
    progress: Progress,
) -> tuple[TrackVerification, ...]:
    checksums = tuple(
        (PcmChecksums(), ar.accumulator(track, SampleFrameCount(track.frames)))
        for track in plan.layout.tracks
    )
    pressings = tuple(
        ar.pressing_accumulator(track, SampleFrameCount(track.frames))
        for track in plan.layout.tracks
    )
    total = sum(file.source.frames for file in plan.files)
    done = 0

    for file in plan.files:
        position = file.start

        def consume(pcm: bytes, filename: str = file.source.path.name) -> None:
            nonlocal position, done
            cancel.check()
            frames = len(pcm) // FRAME_BYTES
            end = position + frames
            for pressing in pressings:
                if pressing is not None:
                    pressing.update(position, pcm)
            for track, (digest, checksum) in zip(
                plan.layout.tracks, checksums, strict=True
            ):
                first = max(position, track.start * FRAMES_PER_SECTOR)
                last = min(end, track.end * FRAMES_PER_SECTOR)
                if first >= last:
                    continue

                samples = pcm[
                    (first - position) * FRAME_BYTES : (last - position) * FRAME_BYTES
                ]
                digest.update(samples)
                if checksum is not None:
                    checksum.update(samples)
                if audio is not None and track_crcs is not None:
                    audio.update(first, samples, observed=True)
                    track_crcs.update(first, samples, observed=True)

            position = end
            done += frames
            progress(f"Verifying {filename}", done, total)

        # Decode once to EOF, including stored pregap audio. Partial FLAC reads
        # cannot establish the complete decoded length or validate its MD5.
        file.source.stream(
            (
                SampleRange(
                    SampleFramePosition(0), SampleFramePosition(file.source.frames)
                ),
            ),
            cancel,
            consume,
        )

    tracks = []
    for track, (digest, checksum), pressing in zip(
        plan.layout.tracks, checksums, pressings, strict=True
    ):
        measured = digest.digest()
        if measured.frames != track.frames:
            raise ValueError(f"Track {track.number:02d} has missing audio")
        tracks.append(
            TrackVerification(
                number=track.number,
                digest=measured,
                accuraterip=ar.verify(
                    track,
                    checksum.digest() if checksum is not None else None,
                    pressings=pressing,
                    cancel=cancel,
                ),
            )
        )
    return tuple(tracks)


def verify_rip(
    plan: RipPlan,
    accuraterip: AccurateRipProvider,
    ctdb: CTDBProvider,
    mode: FetchMode,
    cancel: CancellationToken,
    progress: Progress = lambda *_: None,
    *,
    ar_snapshot: AccurateRipSnapshot | None = None,
    ctdb_snapshot: CTDBSnapshot | None = None,
) -> RipCheck:
    validate_sources(plan, cancel)
    progress("Looking up verification records", 0, 0)
    ar_snapshot = ar_snapshot or accuraterip.lookup(disc_id(plan.layout), cancel, mode)
    ar = AccurateRipVerifier(plan.layout, None, enabled=True, snapshot=ar_snapshot)
    audio = None
    track_crcs = None
    try:
        disc = disc_geometry(plan.layout)
    except ValueError as error:
        result = CTDBResult(VerificationStatus.UNAVAILABLE, str(error))
    else:
        ctdb_snapshot = ctdb_snapshot or ctdb.lookup(plan.layout, cancel, mode)
        if ctdb_snapshot.disc != disc:
            raise ValueError("CTDB snapshot belongs to another album")
        audio = CTDBAccumulator(disc)
        track_crcs = TrackCRCs(disc)
        database = ctdb_snapshot.database
        result = CTDBResult(
            status=VerificationStatus.ABSENT
            if ctdb_snapshot.status == LookupStatus.ABSENT
            or (database is not None and not database.entries)
            else VerificationStatus.UNAVAILABLE,
            detail=ctdb_snapshot.detail,
            disc_id=disc.identifier,
            source_sha256=database.source_sha256 if database else None,
            checksum_window=SampleRange(
                SampleFramePosition(disc.start_sector * 588 + STRIDE_FRAMES),
                SampleFramePosition(disc.start_sector * 588 + disc.window_end),
            ),
            database_entries=len(database.entries) if database is not None else None,
        )

    tracks = _read_tracks(plan, ar, audio, track_crcs, cancel, progress)
    result = replace(
        result,
        tracks=tuple(
            CTDBTrackResult(t.number, result.status, result.detail)
            for t in plan.layout.tracks
        ),
    )
    if audio is not None:
        result = replace(result, crc32=audio.crc(0))
        if (
            ctdb_snapshot is not None
            and ctdb_snapshot.database is not None
            and ctdb_snapshot.database.entries
        ):
            result = match_disc(audio, ctdb_snapshot.database, result, cancel)
            result = match_tracks(track_crcs, ctdb_snapshot.database, result, cancel)
    validate_sources(plan, cancel)
    return RipCheck(plan, RipResult(tracks, result), ar_snapshot, ctdb_snapshot, audio)
