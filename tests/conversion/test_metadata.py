"""Codec-valid fields and artwork roles survive the native conversion boundary."""

from pathlib import Path

import pytest
from encoding.helpers import PNG, pcm
from splitting.test_split import read_audio, write_audio

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags, OutputPreset
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder, validate_metadata
from openaudiocopy.encoding.input import EncoderMetadata, prepare_metadata
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.encoding.queue import EncodingQueue


@pytest.mark.parametrize("preset", [OutputPreset(), WAVE_OUTPUT])
def test_valid_flac_comment_names_survive_conversion(
    tmp_path: Path, preset: OutputPreset
) -> None:
    # This fixture reaches the reference encoder directly, without AudioTags.
    # The space and punctuation names are legal RFC 9639 comments.
    tags = (
        ("ALBUM ARTIST", "Example"),
        ("ALBUM ARTIST", "Another"),
        ("-CUSTOM.FIELD:}", "Value"),
        ("123", "Numbers"),
        ("Name With Spaces", "Mixed case"),
    )
    source = tmp_path / "original.flac"
    write_audio(source, pcm(), tags)
    token = CancellationToken()
    plan = prepare_conversion((source,), tmp_path, ConversionOptions((preset,)), token)
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        result = run_conversion(plan, queue, token)
        assert result.status == "Completed", result.error
        output = result.tasks[0].request.destination
        assert read_audio(output) == pcm()
        if preset.codec == "flac":
            assert read_metadata(output).tags == tuple((k.upper(), v) for k, v in tags)
            assert not plan.warnings
        else:
            assert "Metadata tags" in plan.warnings[0]
    finally:
        queue.close()


@pytest.mark.parametrize("name", ["A=B", "日本語"])
def test_codec_limits_are_checked_by_the_adapter(name: str) -> None:
    native = AudioTags(((name, "Value"),))
    with pytest.raises(EncoderError, match="Vorbis comment names"):
        validate_metadata(prepare_metadata(native, OutputPreset()))
    assert prepare_metadata(native, WAVE_OUTPUT) == EncoderMetadata()


def test_back_cover_only_is_included_in_wave_split_loss_preview(tmp_path: Path) -> None:
    raw = tmp_path / "source.pcm"
    raw.write_bytes(pcm())
    digest = PcmChecksums()
    digest.update(pcm())
    preset, token = OutputPreset(), CancellationToken()
    picture = AudioPicture(PNG, role=4, description="Back")
    source = tmp_path / "source.flac"
    encode_flac(
        raw,
        source,
        digest.digest(),
        prepare_metadata(AudioTags(pictures=(picture,)), preset),
        preset,
        resolve_encoder(preset, token),
        token,
        lambda *_: None,
    )
    assert read_metadata(source).pictures == ()
    cue = tmp_path / "source.cue"
    cue.write_text('FILE "source.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n')
    plan = prepare_split(cue, tmp_path, SplitOptions(SplitMode.CORRECTED), token)
    assert any("cover artwork" in warning for warning in plan.warnings)
