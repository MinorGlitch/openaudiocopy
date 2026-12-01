"""Source ranges compare exact PCM, including decoded saved FLAC files."""

from dataclasses import replace
from pathlib import Path

import pytest
from openaudiocopy_flac import executable
from support.playback import region, wave_file
from support.scripted_drive import ScriptedBackend

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.encoding.process import run_process
from openaudiocopy.playback.disc import DiscSource


def test_hardware_source_exact_unaligned_range_and_transfer_limit() -> None:
    backend = ScriptedBackend()
    backend.info = replace(backend.info, max_read_sectors=SectorCount(1))
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    pcm = bytearray()
    DiscSource(drive).stream((region(123, 3000),), CancellationToken(), pcm.extend)
    assert pcm == backend.raw[123 * 4 : 3000 * 4]
    assert backend.reads == 6
    assert all(c.closed for c in backend.connections)


def test_hardware_reopen_rejects_changed_media() -> None:
    backend = ScriptedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    backend.snapshot = replace(backend.snapshot, generation="replaced")
    with pytest.raises(DeviceError) as error:
        DiscSource(drive).stream(
            (region(0, 588),), CancellationToken(), lambda _pcm: None
        )
    assert error.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert all(c.closed for c in backend.connections)


@pytest.mark.parametrize("flac", [False, True])
def test_saved_audio_exact_ranges_and_file_replacement(
    tmp_path: Path, flac: bool
) -> None:
    path = tmp_path / "audio.wav"
    expected = wave_file(path)
    if flac:
        encoded = path.with_suffix(".flac")
        run_process(
            (str(executable()), "--silent", "-o", str(encoded), str(path)),
            CancellationToken(),
        )
        path = encoded
    source = FileSource.inspect(path)
    pcm = bytearray()
    source.stream(
        (region(51, 1999), region(5000, 9999)), CancellationToken(), pcm.extend
    )
    assert pcm == expected[51 * 4 : 1999 * 4] + expected[5000 * 4 : 9999 * 4]
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        source.stream((region(0, 10),), CancellationToken(), pcm.extend)


def test_playlist_clips_audio_at_a_known_data_pregap() -> None:
    from openaudiocopy.core.models.disc import (
        DiscLayout,
        DiscTrack,
        TrackIndex,
        TrackKind,
    )
    from openaudiocopy.core.models.units import SectorAddress
    from openaudiocopy.devices.virtual import GeneratedPcm, VirtualDrive
    from openaudiocopy.playback.disc import track_playlist

    layout = DiscLayout(
        "mixed-mode",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(20)),
            DiscTrack(
                2,
                SectorAddress(20),
                SectorAddress(40),
                kind=TrackKind.DATA,
                indices=(TrackIndex(0, SectorAddress(18)),),
            ),
        ),
        SectorAddress(40),
    )
    drive = VirtualDrive(layout, GeneratedPcm())
    playlist = track_playlist(drive, (1, 2))
    assert playlist.ranges == (region(0, 18 * 588),)
    assert playlist.labels == ("Track 01",)
