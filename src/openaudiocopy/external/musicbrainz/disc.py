"""MusicBrainz Disc ID from the audio session's TOC, independent of pregaps."""

import base64
import hashlib
from urllib.parse import quote_plus, urlencode

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind


def audio_toc(layout: DiscLayout) -> tuple[tuple[DiscTrack, ...], int]:
    tracks = tuple(t for t in layout.tracks if t.kind == TrackKind.AUDIO)
    if not tracks:
        raise ValueError("Metadata lookup requires audio tracks")
    session = layout.session_for(tracks[0])
    if any(layout.session_for(track) != session for track in tracks):
        raise ValueError("MusicBrainz lookup requires one audio session")
    if tuple(t.number for t in tracks) != tuple(
        range(tracks[0].number, tracks[-1].number + 1)
    ):
        raise ValueError("MusicBrainz lookup requires consecutive audio track numbers")
    end = min(
        (
            t.start
            for t in layout.tracks
            if t.kind == TrackKind.DATA and t.start > tracks[-1].start
        ),
        default=session.lead_out,
    )
    # A later data session does not extend the audio disc's TOC.
    return tracks, min(end, session.lead_out)


def disc_id(layout: DiscLayout) -> str:
    tracks, lead_out = audio_toc(layout)
    offsets = {track.number: track.start + 150 for track in tracks}
    payload = f"{tracks[0].number:02X}{tracks[-1].number:02X}{lead_out + 150:08X}"
    payload += "".join(f"{offsets.get(number, 0):08X}" for number in range(1, 100))
    digest = hashlib.sha1(payload.encode("ascii"), usedforsecurity=False).digest()
    return (
        base64.b64encode(digest).decode("ascii").translate(str.maketrans("+/=", "._-"))
    )


ATTACH_PAGE = "https://musicbrainz.org/cdtoc/attach"


def attach_url(layout: DiscLayout) -> str:
    """The MusicBrainz page that attaches this disc's ID to a release.

    MusicBrainz takes disc IDs only on its website, where the user picks the
    release and submits the edit. The TOC is the first and last track, the
    lead-out and each track's start, all in frames with the 150-frame lead-in.
    """
    tracks, lead_out = audio_toc(layout)
    toc = [tracks[0].number, tracks[-1].number, lead_out + 150]
    toc.extend(track.start + 150 for track in tracks)
    query = urlencode(
        {"id": disc_id(layout), "tracks": len(tracks), "toc": " ".join(map(str, toc))},
        quote_via=quote_plus,
    )
    return f"{ATTACH_PAGE}?{query}"
