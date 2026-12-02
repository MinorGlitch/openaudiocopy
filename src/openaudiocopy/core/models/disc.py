"""Disc geometry is separate from editable album and track metadata."""

import hashlib
import json
from dataclasses import asdict, dataclass
from enum import StrEnum

from .emphasis import DiscEmphasis, Emphasis
from .units import SampleFrameCount, SectorAddress, SectorCount, sector_frames


def toc_fingerprint(tracks: tuple[tuple[int, int], ...], lead_out: int) -> str:
    """Stable geometry identity shared by library records and extraction runs."""
    return hashlib.sha256(
        json.dumps([tracks, lead_out], separators=(",", ":")).encode()
    ).hexdigest()


# The part of a data track's pregap that is always recorded as data: its last
# two seconds, by ECMA-130 clause 20. Audio is never read from it.
DATA_CODED_PREGAP_SECTORS = SectorCount(150)


class TrackKind(StrEnum):
    AUDIO = "audio"
    DATA = "data"


@dataclass(frozen=True, slots=True)
class TrackIndex:
    number: int
    position: SectorAddress
    # A sector beside the boundary carries no position frame, so the index is
    # one sector away on one side. An INDEX 00 is placed after that sector and
    # can begin one sector earlier; a higher index is placed on it and can
    # begin one sector later.
    approximate: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.number <= 99:
            raise ValueError("Index number must be between 0 and 99")
        if type(self.approximate) is not bool:
            raise ValueError("Index certainty must be boolean")


@dataclass(frozen=True, slots=True)
class DiscTrack:
    number: int
    start: SectorAddress
    end: SectorAddress
    kind: TrackKind = TrackKind.AUDIO
    indices: tuple[TrackIndex, ...] = ()
    pregap_known: bool = True
    indices_complete: bool = True
    emphasis: DiscEmphasis = DiscEmphasis()
    copy_permitted: bool = False
    # Gap detection could not determine the pregap or the higher indices, and
    # the track is treated as having none. Nothing was measured.
    gap_assumed: bool = False
    # Gap detection could not determine this data track's pregap. The audio
    # before it is taken to end where the shortest data-coded pregap would
    # begin. Nothing was measured, and the pregap itself stays unknown.
    data_boundary_assumed: bool = False

    def __post_init__(self) -> None:
        if not 1 <= self.number <= 99:
            raise ValueError("Track number must be between 1 and 99")

        if self.end <= self.start:
            raise ValueError("Track extent must contain at least one sector")
        if any(
            type(value) is not bool
            for value in (
                self.pregap_known,
                self.indices_complete,
                self.copy_permitted,
                self.gap_assumed,
                self.data_boundary_assumed,
            )
        ):
            raise ValueError("Index discovery status must be boolean")
        if self.gap_assumed and not (self.pregap_known and self.indices_complete):
            raise ValueError("An assumed gap leaves no boundary of the track open")
        if self.data_boundary_assumed and self.kind != TrackKind.DATA:
            raise ValueError("Only a data track has an assumed data boundary")
        if self.data_boundary_assumed and self.pregap_known:
            raise ValueError("A measured pregap leaves no data boundary to assume")
        if not isinstance(self.emphasis, DiscEmphasis):
            raise ValueError("Track requires typed pre-emphasis observations")
        if not self.pregap_known and any(index.number == 0 for index in self.indices):
            raise ValueError("An unknown pregap cannot have an INDEX 00 boundary")

        for index in self.indices:
            if index.number == 0 and index.position > self.start:
                raise ValueError("INDEX 00 must not follow INDEX 01")

            if index.number == 1 and index.position != self.start:
                raise ValueError("INDEX 01 must equal the TOC track start")

            if index.number >= 2 and not self.start < index.position < self.end:
                raise ValueError("Additional indices must be inside the track")

        for previous, current in zip(self.indices, self.indices[1:], strict=False):
            if (
                current.number <= previous.number
                or current.position < previous.position
            ):
                raise ValueError(
                    "Track indices must have increasing numbers and positions"
                )

    @property
    def pre_emphasis(self) -> bool:
        return self.emphasis.status == Emphasis.PRESENT

    @property
    def pregap_start(self) -> SectorAddress:
        """Known INDEX 00, or the conservative INDEX 01 read boundary.

        Callers must check pregap_known before interpreting the difference as a
        measured gap length. An unknown pregap is never reported as zero.
        """
        return (
            self.indices[0].position
            if self.indices and self.indices[0].number == 0
            else self.start
        )

    @property
    def sectors(self) -> SectorCount:
        return SectorCount(self.end - self.start)

    @property
    def frames(self) -> SampleFrameCount:
        return sector_frames(self.sectors)


def audio_end_before_data(audio: DiscTrack, data: DiscTrack) -> SectorAddress | None:
    """Where an audio track ends before the data track that follows it.

    A measured INDEX 00 is that end. An assumed boundary lies the shortest
    data-coded pregap before the data track's INDEX 01, and never before the
    audio track's own INDEX 01. None while neither is established.
    """
    if data.pregap_known:
        return min(audio.end, data.pregap_start)
    if not data.data_boundary_assumed:
        return None

    assumed = data.start - DATA_CODED_PREGAP_SECTORS
    return SectorAddress(max(audio.start, min(audio.end, assumed)))


@dataclass(frozen=True, slots=True)
class DiscSession:
    number: int
    first_track: int
    last_track: int
    lead_out: SectorAddress

    def __post_init__(self) -> None:
        if (
            not 1 <= self.number <= 99
            or not 1 <= self.first_track <= self.last_track <= 99
        ):
            raise ValueError("Invalid session or track range")
        if type(self.lead_out) is not int or self.lead_out <= 0:
            raise ValueError("Invalid session lead-out")


@dataclass(frozen=True, slots=True)
class DiscLayout:
    media_id: str
    tracks: tuple[DiscTrack, ...]
    lead_out: SectorAddress
    sessions: tuple[DiscSession, ...] = ()

    @property
    def gaps_known(self) -> bool:
        return all(track.pregap_known for track in self.tracks)

    def session_for(self, track: DiscTrack) -> DiscSession:
        return next(
            session
            for session in self.sessions
            if session.first_track <= track.number <= session.last_track
        )

    def data_after(self, track: DiscTrack) -> DiscTrack | None:
        """The data track that follows an audio track within its session."""
        position = self.tracks.index(track)
        if track.kind != TrackKind.AUDIO or position + 1 == len(self.tracks):
            return None

        following = self.tracks[position + 1]
        if following.kind != TrackKind.DATA:
            return None
        if self.session_for(following) != self.session_for(track):
            return None
        return following

    def audio_regions(self) -> tuple[tuple[SectorAddress, SectorAddress], ...]:
        """Continuous readable PCM, excluding data pregaps and session holes.

        Audio before a data track ends at that track's measured INDEX 00, or at
        its assumed data boundary once gap detection has left the pregap open.
        Until either is established the audio track's program is excluded.
        Unknown audio pregaps are conservatively excluded at the beginning; no
        inferred two-second gap is introduced.
        """
        regions: list[tuple[SectorAddress, SectorAddress]] = []
        for session in self.sessions:
            members = tuple(
                track
                for track in self.tracks
                if session.first_track <= track.number <= session.last_track
            )
            session_regions: list[tuple[SectorAddress, SectorAddress]] = []
            for index, track in enumerate(members):
                if track.kind != TrackKind.AUDIO:
                    continue
                start, end = track.pregap_start, track.end
                following = members[index + 1] if index + 1 < len(members) else None
                if following is not None and following.kind == TrackKind.DATA:
                    boundary = audio_end_before_data(track, following)
                    # The known INDEX 00 lies before this audio INDEX 01.
                    # An unknown later data boundary only excludes program
                    # audio; it cannot invalidate the preceding pregap.
                    end = track.start if boundary is None else boundary
                if start >= end:
                    continue

                if session_regions and session_regions[-1][1] >= start:
                    prior_start, prior_end = session_regions[-1]
                    session_regions[-1] = (prior_start, max(prior_end, end))
                else:
                    session_regions.append((start, end))
            regions.extend(session_regions)
        return tuple(regions)

    @property
    def toc_hash(self) -> str:
        base = toc_fingerprint(
            tuple((t.number, t.start) for t in self.tracks), self.lead_out
        )
        if len(self.sessions) == 1:
            return base
        return hashlib.sha256(
            json.dumps(
                [base, [asdict(session) for session in self.sessions]],
                sort_keys=True,
            ).encode()
        ).hexdigest()

    def __post_init__(self) -> None:
        if not self.media_id or not self.tracks:
            raise ValueError("A disc needs a media identity and at least one track")
        if not self.sessions:
            object.__setattr__(
                self,
                "sessions",
                (
                    DiscSession(
                        1,
                        self.tracks[0].number,
                        self.tracks[-1].number,
                        self.lead_out,
                    ),
                ),
            )
        expected = tuple(range(1, len(self.sessions) + 1))
        if tuple(item.number for item in self.sessions) != expected:
            raise ValueError("Sessions must be complete and ordered from one")
        covered = []
        prior_end = 0
        for session in self.sessions:
            members = tuple(
                track
                for track in self.tracks
                if session.first_track <= track.number <= session.last_track
            )
            # Virtual sources may intentionally omit track numbers. The full-TOC
            # decoder separately requires every physical track descriptor.
            if (
                not members
                or members[0].number != session.first_track
                or members[-1].number != session.last_track
            ):
                raise ValueError("Session track range differs from the TOC")
            if (session.number > 1 and members[0].pregap_start < prior_end) or members[
                -1
            ].end > session.lead_out:
                raise ValueError("Tracks overlap session boundaries")
            covered.extend(track.number for track in members)
            prior_end = session.lead_out
        if (
            tuple(covered) != tuple(track.number for track in self.tracks)
            or prior_end != self.lead_out
        ):
            raise ValueError("Sessions must cover every track and the final lead-out")

        for previous, current in zip(self.tracks, self.tracks[1:], strict=False):
            if current.number <= previous.number or current.start < previous.end:
                raise ValueError(
                    "Tracks must have increasing numbers and nonoverlapping extents"
                )

            if current.pregap_start < previous.start:
                raise ValueError("Pregap starts before the preceding track's INDEX 01")
            if current.data_boundary_assumed and self.data_after(previous) != current:
                raise ValueError(
                    "An assumed data boundary needs audio before it in the session"
                )
            if any(
                index.number >= 2 and index.position >= current.pregap_start
                for index in previous.indices
            ):
                raise ValueError(
                    "Additional indices overlap the following track's pregap"
                )

        if self.tracks[0].data_boundary_assumed:
            raise ValueError(
                "An assumed data boundary needs audio before it in the session"
            )
        if self.tracks[-1].end > self.lead_out:
            raise ValueError("Track extends beyond lead-out")


@dataclass(frozen=True, slots=True)
class DriveInfo:
    identifier: str
    name: str
    virtual: bool
    max_read_sectors: SectorCount = SectorCount(75)
    supports_c2: bool = False
    supports_cache_bypass: bool = False
    supports_fresh_reads: bool = False
    requires_cache_bypass: bool = False
    # A stretch of audio at least this long can be read twice in succession
    # without the second reading coming from the drive's cache. Zero when a
    # repeated read is always a new one.
    fresh_sweep_sectors: SectorCount = SectorCount(0)

    def __post_init__(self) -> None:
        if not self.identifier or self.max_read_sectors <= 0:
            raise ValueError("Drive identifier and positive read limit are required")
        if self.fresh_sweep_sectors < 0:
            raise ValueError("Sweep length must not be negative")
        if self.requires_cache_bypass and not (
            self.supports_cache_bypass and self.supports_fresh_reads
        ):
            raise ValueError(
                "Required cache handling must be supported by a fresh-reading source"
            )
