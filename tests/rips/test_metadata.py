import struct
from pathlib import Path

from encoding.helpers import PNG
from fixtures.ctdb.repair.helpers import ORIGINAL, damage

from openaudiocopy.application.rips.model import RipInput
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.audiofiles.tagging import flac
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags, OutputPreset
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import prepare_metadata
from openaudiocopy.external.resources import FetchMode

from .helpers import client, image, read


def test_flac_repair_preserves_native_metadata_and_removes_stale_gain(
    tmp_path: Path,
) -> None:
    cue = image(tmp_path, damage())
    raw = tmp_path / "audio.pcm"
    raw.write_bytes(damage())
    preset = OutputPreset()
    token = CancellationToken()
    tags = AudioTags(
        (
            ("ARTIST", "One"),
            ("ARTIST", "Two"),
            ("COMMENT", "first\nsecond"),
            ("REPLAYGAIN_TRACK_GAIN", "-3.0 dB"),
        ),
        (AudioPicture(PNG, 4, "Back"),),
    )
    digest = PcmChecksums()
    digest.update(raw.read_bytes())
    destination = tmp_path / "image.flac"
    encode_flac(
        raw,
        destination,
        digest.digest(),
        prepare_metadata(tags, preset),
        preset,
        resolve_encoder(preset, token),
        token,
        lambda *_: None,
    )
    original = flac.inspect(destination)
    prefix = flac.update(original, TagEdit((FieldEdit("CUSTOM~FIELD", ("Keep",)),)))
    encoded_audio = destination.read_bytes()[original.audio_start :]
    destination.write_bytes(prefix + encoded_audio)
    original = flac.inspect(destination)
    cue.write_text(cue.read_text().replace("image.wav", "image.flac"))
    original_cue = cue.read_bytes()

    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(RipInput((cue,)))
    proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
    service.apply(identifier, proposal, FetchMode.OFFLINE, token)
    assert read(destination) == ORIGINAL
    changed = flac.inspect(destination)
    assert changed.tags.values == tuple(
        (k, v) for k, v in original.tags.values if not k.startswith("REPLAYGAIN_")
    )
    assert changed.tags.pictures == original.tags.pictures
    assert cue.read_bytes() == original_cue
    store.close()


def test_wave_repair_preserves_non_audio_chunks(tmp_path: Path) -> None:
    cue = image(tmp_path, damage())
    path = tmp_path / "image.wav"
    data = path.read_bytes()
    extra = b"JUNK" + struct.pack("<I", 6) + b"abcdef"
    data = data[:4] + struct.pack("<I", len(data) - 8 + len(extra)) + data[8:] + extra
    path.write_bytes(data)
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(RipInput((cue,)))
    token = CancellationToken()
    proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
    service.apply(identifier, proposal, FetchMode.OFFLINE, token)
    assert read(path) == ORIGINAL
    assert path.read_bytes().endswith(extra)
    store.close()
