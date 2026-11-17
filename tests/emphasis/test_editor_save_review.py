"""Editor exports preserve current state, selections and unrelated metadata."""

from dataclasses import replace
from pathlib import Path

import pytest
from audio_codecs.helpers import decode, encode, pcm
from encoding.helpers import PNG

from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.application.editor.storage import PcmStorage
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.tags import FIELDS
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    AudioPicture,
    AudioTags,
    OutputPreset,
)
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis_tags import EMPHASIS_FIELDS, with_emphasis


def _range(first: int, last: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(last))


def _metadata() -> AudioTags:
    return AudioTags(
        (
            ("ARTIST", "One"),
            ("ARTIST", "Two"),
            ("COMPOSER", "First"),
            ("COMPOSER", "Second"),
            ("COMMENT", "First line\nSecond line"),
            ("REPLAYGAIN_TRACK_GAIN", "-15.13 dB"),
            ("REPLAYGAIN_TRACK_PEAK", "0.9"),
        ),
        (AudioPicture(PNG, 3, "Front"), AudioPicture(PNG, 4, "Back")),
    )


def _check_metadata(tags: AudioTags) -> None:
    assert tags.pictures == _metadata().pictures
    assert tuple(
        pair for pair in tags.values if pair[0].upper() not in EMPHASIS_FIELDS
    ) == tuple(pair for pair in _metadata().values if pair[0] not in FIELDS)


@pytest.mark.parametrize("suffix", [".flac", ".m4a"])
@pytest.mark.parametrize("state", [None, *Emphasis])
def test_save_as_after_whole_replacement_keeps_only_current_state(
    tmp_path: Path, suffix: str, state: Emphasis | None
) -> None:
    token = CancellationToken()
    source = tmp_path / "original.flac"
    original_states = (
        EmphasisRegion(0, 3000, Emphasis.PRESENT),
        EmphasisRegion(3000, 6000, Emphasis.CORRECTED),
    )
    encode(
        source,
        OutputPreset(),
        pcm(6000),
        with_emphasis(_metadata(), original_states),
    )
    original_file = source.read_bytes()
    document = open_document(source, token, working_directory=tmp_path)
    document.silence(_range(0, 6000), 0)
    storage = PcmStorage(tmp_path)
    incoming = pcm(2000)[::-1]
    snapshot = storage.append((incoming,), 2000, token)
    expected = () if state is None else (EmphasisRegion(0, 2000, state),)
    snapshot = replace(snapshot, emphasis=expected)
    document.splice(_range(0, 0), snapshot, "Paste")
    assert document.snapshot.emphasis == expected

    destination = tmp_path / ("saved-as" + suffix)
    save_audio(document.snapshot, document.metadata.tags, destination, None, token)
    assert source.read_bytes() == original_file
    assert decode(destination) == incoming
    saved = open_document(destination, token, working_directory=tmp_path)
    assert saved.snapshot.emphasis == expected
    tags = read_file_metadata(destination).tags
    _check_metadata(tags)
    if state is None:
        assert not any(key.upper() in EMPHASIS_FIELDS for key, _ in tags.values)
    elif state in (Emphasis.UNKNOWN, Emphasis.CONFLICT):
        assert ("PRE_EMPHASIS", state.value) in tags.values
    elif state == Emphasis.CORRECTED:
        assert ("DEEMPHASIS", "50/15us") in tags.values


@pytest.mark.parametrize("suffix", [".flac", ".m4a"])
@pytest.mark.parametrize("selected", [_range(1500, 4500), _range(2500, 3500)])
def test_selection_export_uses_file_relative_current_intervals(
    tmp_path: Path, suffix: str, selected: SampleRange
) -> None:
    token = CancellationToken()
    source = tmp_path / ("original" + suffix)
    regions = (
        EmphasisRegion(0, 2000, Emphasis.PRESENT),
        EmphasisRegion(2000, 4000, Emphasis.UNKNOWN),
        EmphasisRegion(4000, 6000, Emphasis.CORRECTED),
    )
    preset = OutputPreset()
    if suffix == ".m4a":
        preset = OutputPreset(identifier="alac", settings=AlacSettings())
    audio = pcm(6000)
    encode(source, preset, audio, with_emphasis(_metadata(), regions))
    original = source.read_bytes()
    document = open_document(source, token, working_directory=tmp_path)
    selection = document.snapshot.slice(selected.start, selected.frames)
    destination = tmp_path / ("selection" + suffix)
    save_audio(selection, document.metadata.tags, destination, None, token)
    saved = open_document(destination, token, working_directory=tmp_path)
    assert saved.snapshot.emphasis == selection.emphasis
    assert decode(destination) == audio[selected.start * 4 : selected.end * 4]
    _check_metadata(saved.metadata.tags)
    assert source.read_bytes() == original
    assert document.snapshot.emphasis == regions


def test_empty_audio_refuses_save_without_changing_destination(tmp_path: Path) -> None:
    token = CancellationToken()
    destination = tmp_path / "existing.flac"
    original = b"Retain this existing output"
    destination.write_bytes(original)
    storage = PcmStorage(tmp_path)
    empty = storage.append((), 0, token)
    with pytest.raises(ValueError, match="There is no audio to save"):
        save_audio(empty, _metadata(), destination, None, token)
    assert destination.read_bytes() == original
    assert not tuple(tmp_path.glob(".oac-save-*"))
