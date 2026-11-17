"""Generate an ordinary damaged image/CUE for the saved-rip workflow, offline."""

import shutil
import tempfile
import wave
from pathlib import Path

from openaudiocopy.application.rips.model import RipInput
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.output import AlbumMetadata, CueIndex, CueSheet, CueTrack
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.outputs.cue import render_cue

from .audio import AlbumPcm
from .catalog import Album


def create_rip(
    album: Album,
    root: Path,
    cancel: CancellationToken,
    *,
    damaged: bool = True,
) -> RipInput:
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=album.key + "-", dir=root))
    layout = album.layout
    tracks = tuple(t for t in layout.tracks if t.kind == TrackKind.AUDIO)
    source = AlbumPcm(layout)
    frames = tracks[-1].end * 588
    bad = tracks[0].start * 588 + 7000
    filename = "album.wav"
    try:
        with wave.open(str(directory / filename), "wb") as stream:
            stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
            for first in range(0, frames, 8192):
                cancel.check()
                count = min(8192, frames - first)
                pcm = source.read(SampleFramePosition(first), SampleFrameCount(count))
                if damaged and first <= bad < first + count:
                    data = bytearray(pcm)
                    data[(bad - first) * 4] ^= 137
                    pcm = bytes(data)
                stream.writeframesraw(pcm)
        sheet = CueSheet(
            filename="album.cue",
            session_number=1,
            album=AlbumMetadata(album.title),
            tracks=tuple(
                CueTrack(
                    number=track.number,
                    title=f"Track {track.number:02d}",
                    performer="",
                    indices=tuple(
                        CueIndex(
                            index.number,
                            filename,
                            SampleFramePosition(index.position * 588),
                        )
                        for index in track.indices
                    ),
                )
                for track in tracks
            ),
        )
        cue = directory / sheet.filename
        cue.write_text(render_cue(sheet), encoding="utf-8")
        return RipInput((cue,))
    except BaseException:
        shutil.rmtree(directory)
        raise
