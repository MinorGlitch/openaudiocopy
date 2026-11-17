"""Playback-state edits invalidate gains through every native tag adapter."""

import hashlib
from pathlib import Path

import pytest
from audio_codecs.helpers import encode, pcm

from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.audiofiles.tagging.adapter import inspect_tags
from openaudiocopy.audiofiles.tagging.container_writer import compressed_hash
from openaudiocopy.audiofiles.tagging.model import PrefixTags
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.tags import FIELDS
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    AudioTags,
    Mp3Settings,
    OpusSettings,
    OutputPreset,
)
from openaudiocopy.core.tagging.loudness import invalidate_changed_emphasis
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit

GAINS = tuple((name, "0" if name.startswith("R128") else "-15.13") for name in FIELDS)


@pytest.mark.parametrize(
    ("name", "before", "after"),
    [
        ("PRE_EMPHASIS", ("0",), ("1",)),
        ("PRE_EMPHASIS", ("1",), ()),
        ("DEEMPHASIS", (), ("50/15us",)),
        ("DEEMPHASIS", ("50/15us",), ()),
        ("OAC_EMPHASIS_RANGES", ('[[0,100,"absent"]]',), ('[[0,100,"present"]]',)),
    ],
)
def test_changed_indications_remove_all_gain_and_peak_fields(
    name: str, before: tuple[str, ...], after: tuple[str, ...]
) -> None:
    original = AudioTags(tuple((name.lower(), v) for v in before) + GAINS)
    edit = TagEdit(
        (FieldEdit(name, after), FieldEdit("REPLAYGAIN_TRACK_GAIN", ("-2",)))
    )
    resolved, warnings = invalidate_changed_emphasis(original, edit)
    assert warnings and "Rescan" in warnings[0]
    assert all(k not in FIELDS for k, _ in resolved.apply(original).values)
    assert tuple(v for k, v in resolved.apply(original).values if k == name) == after


@pytest.mark.parametrize(
    "edit",
    [
        TagEdit(),
        TagEdit((FieldEdit("TITLE", ("New",)),)),
        TagEdit((FieldEdit("PRE_EMPHASIS", ("1",)),)),
    ],
)
def test_unrelated_or_unchanged_edits_keep_measured_loudness(edit: TagEdit) -> None:
    original = AudioTags((("PRE_EMPHASIS", "1"),) + GAINS)
    resolved, warnings = invalidate_changed_emphasis(original, edit)
    assert resolved == edit and not warnings
    assert all(pair in resolved.apply(original).values for pair in GAINS)


@pytest.mark.parametrize(
    ("suffix", "preset"),
    [
        ("flac", OutputPreset()),
        ("mp3", OutputPreset(identifier="mp3", settings=Mp3Settings())),
        ("m4a", OutputPreset(identifier="alac", settings=AlacSettings())),
        ("opus", OutputPreset(identifier="opus", settings=OpusSettings())),
    ],
)
def test_tag_publication_removes_stale_gains_without_changing_audio(
    tmp_path: Path, suffix: str, preset: OutputPreset
) -> None:
    path = tmp_path / f"audio.{suffix}"
    token = CancellationToken()
    tags = AudioTags((("PRE_EMPHASIS", "0"), ("TITLE", "Keep")) + GAINS)
    encode(path, preset, pcm(44100), tags)
    before = inspect_tags(path)
    if isinstance(before, PrefixTags):
        original_audio = hashlib.sha256(
            path.read_bytes()[before.audio_start :]
        ).hexdigest()
    else:
        original_audio = compressed_hash(path, token)
    edit = TagEdit((FieldEdit("PRE_EMPHASIS", ("1",)),))
    plan = prepare_changes(scan_files((path,), token), {path: edit}, token)
    assert any("ReplayGain values removed" in warning for warning in plan.warnings)
    assert not any(k in FIELDS for k, _ in plan.files[0].prepared.tags.values)

    result = apply_changes(plan, token)
    assert result.status == "Completed", result.error
    after = inspect_tags(path)
    assert ("PRE_EMPHASIS", "1") in after.tags.values
    assert ("TITLE", "Keep") in after.tags.values
    assert not any(k in FIELDS for k, _ in after.tags.values)
    if isinstance(after, PrefixTags):
        actual_audio = hashlib.sha256(
            path.read_bytes()[after.audio_start :]
        ).hexdigest()
    else:
        actual_audio = compressed_hash(path, token)
    assert actual_audio == original_audio
