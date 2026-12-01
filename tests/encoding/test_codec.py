"""Real FLAC, exact metadata and independent decoding of the final pcm_input."""

import hashlib
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from openaudiocopy_flac import executable
from support.encoding import PNG, decode, pcm, pcm_input

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import (
    AudioTags,
    FlacSettings,
    OutputPreset,
    front_cover,
)
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder, verify_flac
from openaudiocopy.encoding.input import EncoderMetadata, prepare_metadata
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.process import EncoderError


@pytest.mark.parametrize("level", [0, 5, 8])
@pytest.mark.parametrize("tags_enabled", [True, False])
def test_real_flac_preserves_pcm_and_final_metadata(
    tmp_path: Path, level: int, tags_enabled: bool
) -> None:
    source = pcm_input(tmp_path)
    preset = OutputPreset(
        settings=FlacSettings(level),
        write_tags=tags_enabled,
        embed_cover=tags_enabled,
    )
    tags = AudioTags(
        (("TITLE", '曲 / "Ω"\nsecond line'), ("ARTIST", "A=B")), front_cover(PNG)
    )
    cancel = CancellationToken()
    identity = resolve_encoder(preset, cancel)
    output = tmp_path / "- 曲 with spaces.flac"
    encode_flac(
        source.path,
        output,
        source.digest,
        prepare_metadata(tags, preset),
        preset,
        identity,
        cancel,
        lambda _state, _done: None,
    )
    assert decode(output) == pcm()
    metadata = read_metadata(output)
    assert metadata.tags == (tags.values if tags_enabled else ())
    assert metadata.pictures == ((PNG,) if tags_enabled else ())
    assert identity.version == "flac 1.5.0" and identity.bundled
    assert (
        identity.sha256 == hashlib.sha256(identity.executable.read_bytes()).hexdigest()
    )


def test_user_selected_executable_and_independent_ffmpeg_decode(tmp_path: Path) -> None:
    program = tmp_path / ("custom flac" + executable().suffix)
    shutil.copy2(executable(), program)
    source = pcm_input(tmp_path)
    preset = OutputPreset(executable=str(program))
    identity = resolve_encoder(preset, CancellationToken())
    assert identity.executable == program and not identity.bundled
    output = tmp_path / "encoded.flac"
    encode_flac(
        source.path,
        output,
        source.digest,
        EncoderMetadata(),
        preset,
        identity,
        CancellationToken(),
        lambda _state, _done: None,
    )
    assert decode(output) == pcm()
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        decoded = subprocess.check_output(
            [ffmpeg, "-v", "error", "-i", str(output), "-f", "s16le", "-"]
        )
        assert decoded == pcm()


def test_modified_encoder_and_wrong_or_truncated_output_are_rejected(
    tmp_path: Path,
) -> None:
    source = pcm_input(tmp_path)
    preset = OutputPreset()
    identity = resolve_encoder(preset, CancellationToken())
    output = tmp_path / "encoded.flac"
    args = (source.path, output, source.digest, EncoderMetadata(), preset)
    with pytest.raises(EncoderError, match="changed"):
        encode_flac(
            *args,
            replace(identity, sha256="wrong"),
            CancellationToken(),
            lambda _state, _done: None,
        )
    encode_flac(*args, identity, CancellationToken(), lambda _state, _done: None)
    with pytest.raises(EncoderError, match="PCM differs"):
        verify_flac(
            output,
            replace(source.digest, sha256="wrong"),
            EncoderMetadata(),
            preset,
            CancellationToken(),
            lambda _done: None,
        )
    with pytest.raises(EncoderError, match="tags differ"):
        verify_flac(
            output,
            source.digest,
            EncoderMetadata(values=(("TITLE", "missing"),)),
            preset,
            CancellationToken(),
            lambda _done: None,
        )
    output.write_bytes(output.read_bytes()[:-50])
    with pytest.raises(EncoderError):
        verify_flac(
            output,
            source.digest,
            EncoderMetadata(),
            preset,
            CancellationToken(),
            lambda _done: None,
        )
