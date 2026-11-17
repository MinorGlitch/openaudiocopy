"""Independent scan/edit/rescan checks for changed playback emphasis."""

import hashlib
from pathlib import Path

import pytest
from audio_codecs.helpers import decode, encode, pcm

from openaudiocopy.application.loudness.scanning import scan_files as scan_loudness
from openaudiocopy.application.loudness.tagging import prepare_gain_tags
from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.audiofiles.tagging.adapter import inspect_tags
from openaudiocopy.audiofiles.tagging.container_writer import compressed_hash
from openaudiocopy.audiofiles.tagging.model import PrefixTags
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.loudness.tags import FIELDS, playback_gain
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    AudioTags,
    Mp3Settings,
    OpusSettings,
    OutputPreset,
)
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit


def _audio_hash(path: Path) -> str:
    original = inspect_tags(path)
    if isinstance(original, PrefixTags):
        return hashlib.sha256(path.read_bytes()[original.audio_start :]).hexdigest()
    return compressed_hash(path, CancellationToken())


@pytest.mark.parametrize(
    ("suffix", "preset"),
    [
        ("flac", OutputPreset()),
        ("mp3", OutputPreset(identifier="mp3", settings=Mp3Settings())),
        ("m4a", OutputPreset(identifier="alac", settings=AlacSettings())),
        ("opus", OutputPreset(identifier="opus", settings=OpusSettings())),
    ],
)
def test_scan_edit_pasted_gains_rescan_and_noop_keep_audio(
    tmp_path: Path, suffix: str, preset: OutputPreset
) -> None:
    path = tmp_path / f"album.{suffix}"
    cancel = CancellationToken()
    encode(path, preset, pcm(44100), AudioTags((("PRE_EMPHASIS", "0"),)))
    audio_hash = _audio_hash(path)
    decoded_hash = hashlib.sha256(decode(path)).hexdigest()

    initial_scan = scan_loudness((path,), cancel, album=True)
    initial_plan = prepare_gain_tags(initial_scan, cancel)
    assert apply_changes(initial_plan, cancel).status == "Completed"
    measured_tags = inspect_tags(path).tags
    for mode in (GainMode.TRACK, GainMode.ALBUM):
        assert playback_gain(measured_tags, mode).available

    # Retain the original measurement after tagging so its source hash is
    # current. Changing emphasis must still prevent publication of this scan.
    stale_scan = scan_loudness((path,), cancel, album=True)
    pasted = tuple(
        FieldEdit(name, tuple(v for k, v in measured_tags.values if k == name))
        for name in FIELDS
    )
    edit = TagEdit((FieldEdit("PRE_EMPHASIS", ("1",)),) + pasted)
    plan = prepare_changes(scan_files((path,), cancel), {path: edit}, cancel)
    assert any("ReplayGain values removed" in text for text in plan.warnings)
    assert apply_changes(plan, cancel).status == "Completed"
    tags = inspect_tags(path).tags
    assert ("PRE_EMPHASIS", "1") in tags.values
    assert not any(key in FIELDS for key, _ in tags.values)
    for mode in (GainMode.TRACK, GainMode.ALBUM):
        assert not playback_gain(tags, mode).available
    with pytest.raises(ValueError, match="changed since loudness scan"):
        prepare_gain_tags(stale_scan, cancel)

    rescanned = scan_loudness((path,), cancel, album=True)
    assert rescanned.files[0].measurement != initial_scan.files[0].measurement
    assert (
        apply_changes(prepare_gain_tags(rescanned, cancel), cancel).status
        == "Completed"
    )
    fresh = inspect_tags(path).tags
    fresh_gains = tuple(pair for pair in fresh.values if pair[0] in FIELDS)
    assert fresh_gains
    noop = TagEdit((FieldEdit("PRE_EMPHASIS", ("1",)), FieldEdit("TITLE", ("Edited",))))
    plan = prepare_changes(scan_files((path,), cancel), {path: noop}, cancel)
    assert not plan.warnings
    assert apply_changes(plan, cancel).status == "Completed"
    assert (
        tuple(pair for pair in inspect_tags(path).tags.values if pair[0] in FIELDS)
        == fresh_gains
    )
    assert _audio_hash(path) == audio_hash
    assert hashlib.sha256(decode(path)).hexdigest() == decoded_hash


@pytest.mark.parametrize(
    ("original", "field"),
    [
        ((("PRE_EMPHASIS", "1"),), FieldEdit("PRE_EMPHASIS", ())),
        ((("DEEMPHASIS", "50/15us"),), FieldEdit("DEEMPHASIS", ())),
        (
            (("OAC_EMPHASIS_RANGES", '[[0,44100,"present"]]'),),
            FieldEdit(
                "OAC_EMPHASIS_RANGES", ('[[0,22050,"present"],[22050,44100,"absent"]]',)
            ),
        ),
    ],
)
def test_removal_and_interval_edits_invalidate_real_flac_tags(
    tmp_path: Path, original: tuple[tuple[str, str], ...], field: FieldEdit
) -> None:
    path = tmp_path / "source.flac"
    cancel = CancellationToken()
    values = original + (
        ("replaygain_track_gain", "-12.00 dB"),
        ("REPLAYGAIN_TRACK_GAIN", "-13.00 dB"),
        ("replaygain_track_peak", "0.5"),
        ("R128_ALBUM_GAIN", "-100"),
    )
    encode(path, OutputPreset(), pcm(44100), AudioTags(values))
    before = _audio_hash(path)
    plan = prepare_changes(
        scan_files((path,), cancel), {path: TagEdit((field,))}, cancel
    )
    assert plan.warnings
    assert apply_changes(plan, cancel).status == "Completed"
    assert not any(key in FIELDS for key, _ in inspect_tags(path).tags.values)
    assert _audio_hash(path) == before
