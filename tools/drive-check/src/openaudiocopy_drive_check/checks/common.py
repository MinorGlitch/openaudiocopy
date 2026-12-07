"""Small helpers the tests share: positions on the disc and readable summaries."""

import hashlib
import re

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.hardware.detection.read_method import probe_position

from ..model import NotSupported


def audio_tracks(layout: DiscLayout) -> tuple[DiscTrack, ...]:
    tracks = tuple(track for track in layout.tracks if track.kind == TrackKind.AUDIO)
    if not tracks:
        raise NotSupported("The disc has no audio track")
    return tracks


def probe_start(layout: DiscLayout) -> SectorAddress:
    """Where read tests read: as Autodetect does, or the first audio track."""
    try:
        return probe_position(layout)
    except DeviceError as error:
        if error.code != DeviceErrorCode.UNSUPPORTED:
            raise
    return audio_tracks(layout)[0].start


def shortest_track(layout: DiscLayout) -> DiscTrack:
    return min(audio_tracks(layout), key=lambda track: track.end - track.start)


def is_silent(block: ReadBlock) -> bool:
    return block.pcm.count(0) == len(block.pcm)


def digest(data: bytes) -> str:
    """A short fingerprint of audio, to compare reads in the report."""
    return hashlib.sha256(data).hexdigest()[:16]


def kbps_label(kbps: int | None) -> str:
    if kbps is None:
        return "unknown"
    return f"{kbps} kB/s ({kbps / 176.4:.1f}x)"


def toc_facts(layout: DiscLayout) -> dict[str, object]:
    """The disc's TOC as the report lists it."""
    return {
        "tracks": [
            {
                "number": track.number,
                "kind": track.kind.value,
                "start": track.start,
                "end": track.end,
            }
            for track in layout.tracks
        ],
        "lead_out": layout.lead_out,
        "sessions": len(layout.sessions) or 1,
        "toc_hash": layout.toc_hash,
    }


def toc_line(layout: DiscLayout) -> str:
    audio = sum(1 for track in layout.tracks if track.kind == TrackKind.AUDIO)
    data = len(layout.tracks) - audio
    minutes, seconds = divmod(layout.lead_out // 75, 60)
    line = f"{audio} audio tracks, lead-out {layout.lead_out} ({minutes}:{seconds:02d})"
    if data:
        line += f", {data} data track(s)"
    if len(layout.sessions) > 1:
        line += f", {len(layout.sessions)} sessions"
    return line


def short_identifier(identifier: str) -> str:
    """The device name at the end of a drive identifier, such as sr0 or CdRom0."""
    return re.split(r"[/\\:]", identifier)[-1] or identifier
