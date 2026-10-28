"""AccurateRip descriptors use audio LBAs; their CDDB component uses the full TOC."""

from dataclasses import dataclass

from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.models.disc import DiscLayout, TrackKind


@dataclass(frozen=True, slots=True)
class AccurateRipDiscId:
    tracks: int
    id1: int
    id2: int
    cddb: int

    def __post_init__(self) -> None:
        if type(self.tracks) is not int or not 1 <= self.tracks <= 99:
            raise ValueError("AccurateRip needs between 1 and 99 audio tracks")

        if any(
            type(value) is not int or not 0 <= value <= 0xFFFFFFFF
            for value in (self.id1, self.id2, self.cddb)
        ):
            raise ValueError("AccurateRip identifiers must be unsigned 32-bit integers")

    @property
    def filename(self) -> str:
        return (
            f"dBAR-{self.tracks:03d}-{self.id1:08x}-{self.id2:08x}-{self.cddb:08x}.bin"
        )

    @property
    def relative_path(self) -> str:
        digits = f"{self.id1:08x}"
        return f"{digits[-1]}/{digits[-2]}/{digits[-3]}/{self.filename}"


def verification_unavailable_reason(layout: DiscLayout) -> str | None:
    """Explain layouts without a verified AccurateRip checksum-boundary convention.

    Disc-ID arithmetic is defined independently, including for unusual TOCs.
    Verification additionally needs an established audio window. Ordinary audio
    and conventional CD-Extra layouts have supported boundaries; other mixed-mode
    or session arrangements require an explicit coverage rule.
    """
    try:
        disc_id(layout)
    except ValueError as error:
        return str(error)

    audio = tuple(track for track in layout.tracks if track.kind == TrackKind.AUDIO)
    session = layout.session_for(audio[0])
    if any(layout.session_for(track) != session for track in audio):
        return "AccurateRip is unavailable for audio spanning multiple sessions"
    if tuple(track.number for track in audio) != tuple(
        range(audio[0].number, audio[-1].number + 1)
    ):
        return "AccurateRip is unavailable for interleaved audio and data tracks"

    if len(layout.sessions) == 1 and audio[-1] == layout.tracks[-1]:
        return None

    if (
        len(layout.sessions) == 2
        and session == layout.sessions[0]
        and audio[0] == layout.tracks[0]
        and audio[-1].number == session.last_track
    ):
        data = layout.tracks[len(audio)]
        if data.start - session.lead_out == 11400:
            return None
        return (
            "AccurateRip is unavailable: the observed audio-session lead-out "
            "differs from the conventional CD-Extra boundary"
        )

    return (
        "AccurateRip is unavailable: this mixed-mode session layout has no "
        "verified checksum-boundary convention"
    )


def disc_id(layout: DiscLayout) -> AccurateRipDiscId:
    if tuple(track.number for track in layout.tracks) != tuple(
        range(1, len(layout.tracks) + 1)
    ):
        raise ValueError("AccurateRip needs a complete TOC numbered from track 1")

    starts = [int(track.start) for track in layout.tracks]
    if any(not 0 <= value <= 0xFFFFFFFF - 150 for value in (*starts, layout.lead_out)):
        raise ValueError("AccurateRip TOC addresses are outside the supported CD range")

    audio = [
        int(track.start) for track in layout.tracks if track.kind == TrackKind.AUDIO
    ]
    addresses = [*audio, int(layout.lead_out)]
    id1 = sum(addresses) & 0xFFFFFFFF
    id2 = (
        sum(index * max(1, address) for index, address in enumerate(addresses, 1))
        & 0xFFFFFFFF
    )

    return AccurateRipDiscId(len(audio), id1, id2, cddb_id(layout))
