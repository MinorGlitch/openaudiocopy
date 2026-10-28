"""Real codec round trips, ordered metadata and immutable source files."""

import hashlib
import json
from pathlib import Path

import pytest
from encoding.helpers import PNG, pcm
from splitting.test_split import read_audio, write_audio

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import (
    AudioPicture,
    AudioTags,
    FlacSettings,
    OutputPreset,
)
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import prepare_metadata
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.queue import EncodingQueue


def test_wav_flac_wav_batch_roundtrip(tmp_path: Path) -> None:
    paths = tuple(tmp_path / name for name in ("曲.name.wav", "second.wav"))
    expected = {p: pcm(5000 + i) for i, p in enumerate(paths)}
    for path, data in expected.items():
        write_audio(path, data)
    original = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        plan = prepare_conversion(
            paths, tmp_path, ConversionOptions(), CancellationToken()
        )
        assert not plan.directory.exists()
        result = run_conversion(plan, queue, CancellationToken())
        assert result.status == "Completed", result.error
        for task in result.tasks:
            assert (
                read_audio(task.request.destination)
                == expected[task.request.artifact.path]
            )
        assert queue.store.sources() == ()
        assert not list(plan.directory.rglob("*.pcm"))
        assert not list(plan.directory.rglob(".encode-*"))

        encoded = tuple(t.request.destination for t in result.tasks)
        plan2 = prepare_conversion(
            encoded, tmp_path, ConversionOptions((WAVE_OUTPUT,)), CancellationToken()
        )
        decoded = run_conversion(plan2, queue, CancellationToken())
        assert decoded.status == "Completed", decoded.error
        assert [read_audio(t.request.destination) for t in decoded.tasks] == list(
            expected.values()
        )
        for path in paths:
            assert (path.read_bytes(), path.stat().st_mtime_ns) == original[path]
        assert not (tmp_path / "encoding.json").exists()
        report = (plan.directory / "conversion.log").read_text()
        assert "decoded PCM matches" in report
        assert "AccurateRip" not in report and "Test CRC" not in report
        saved = json.loads((plan.directory / "encoding.json").read_text())
        assert (
            saved[0]["request"]["artifact"]["digest"]["sha256"]
            == hashlib.sha256(expected[paths[0]]).hexdigest()
        )
    finally:
        queue.close()


def tagged_flac(path: Path) -> AudioTags:
    raw = path.with_suffix(".pcm")
    raw.write_bytes(pcm())
    digest = PcmChecksums()
    digest.update(pcm())
    preset = OutputPreset()
    tags = AudioTags(
        values=(
            ("ARTIST", "One"),
            ("ARTIST", "Two"),
            ("ARTIST", "Two"),
            ("COMPOSER", "A; B"),
            ("COMPOSER", "C"),
            ("GENRE", "Jazz"),
            ("GENRE", "Fusion"),
            ("COMMENT", "first\nline"),
            ("COMMENT", "second"),
            ("TITLE", "Song"),
            ("ALBUM", "Record"),
            ("ALBUMARTIST", "Ensemble"),
            ("TRACKNUMBER", "2"),
        ),
        pictures=(
            AudioPicture(PNG, 3, "Front cover"),
            AudioPicture(PNG, 4, "Back cover Ω"),
        ),
    )
    token = CancellationToken()
    encode_flac(
        raw,
        path,
        digest.digest(),
        prepare_metadata(tags, preset),
        preset,
        resolve_encoder(preset, token),
        token,
        lambda *_: None,
    )
    raw.unlink()
    return tags


def test_multiple_presets_preserve_repeated_tags_and_all_artwork(
    tmp_path: Path,
) -> None:
    source = tmp_path / "original.flac"
    tags = tagged_flac(source)
    original = source.read_bytes()
    options = ConversionOptions(
        presets=(
            OutputPreset(identifier="fast", settings=FlacSettings(0)),
            OutputPreset(identifier="small", settings=FlacSettings(8)),
        ),
        naming=NamingSettings(
            track="%tracknr2% - %title%", folder="%albumartist%/%albumtitle%"
        ),
    )
    plan = prepare_conversion((source,), tmp_path, options, CancellationToken())
    assert not plan.warnings
    queue = EncodingQueue(workers=2, database=tmp_path / "queue.sqlite3")
    try:
        result = run_conversion(plan, queue, CancellationToken())
        assert result.status == "Completed", result.error
        for task in result.tasks:
            metadata = read_metadata(task.request.destination)
            assert metadata.tags == tags.values
            assert [(p.data, p.role, p.description) for p in metadata.artwork] == [
                (p.data, p.role, p.description) for p in tags.pictures
            ]
            assert read_audio(task.request.destination) == pcm()
            assert task.request.destination.name == "02 - Song.flac"
            assert task.request.destination.parent.name == "Record"
        assert source.read_bytes() == original
        for task in result.tasks:
            queue.discard(task.identifier)
        assert source.read_bytes() == original
    finally:
        queue.close()


def test_wave_and_disabled_metadata_losses_are_visible_before_start(
    tmp_path: Path,
) -> None:
    path = tmp_path / "source.flac"
    tagged_flac(path)
    for preset in (WAVE_OUTPUT, OutputPreset(write_tags=False, embed_cover=False)):
        plan = prepare_conversion(
            (path,), tmp_path, ConversionOptions((preset,)), CancellationToken()
        )
        assert len(plan.warnings) == 2
        assert "tags" in plan.warnings[0] and "artwork" in plan.warnings[1].lower()
        assert not plan.directory.exists()


@pytest.mark.parametrize(
    "case", ["duplicate", "same_name", "changed", "malformed", "output_collision"]
)
def test_invalid_inputs_and_collisions_are_refused(tmp_path: Path, case: str) -> None:
    source = tmp_path / "original.wav"
    write_audio(source, pcm())
    paths = (source,)
    if case == "duplicate":
        paths = (source, source)
    if case == "same_name":
        other = tmp_path / "other" / source.name
        other.parent.mkdir()
        write_audio(other, pcm())
        paths = (source, other)
    if case == "malformed":
        source.write_bytes(source.read_bytes()[:-1])
    if case in ("duplicate", "same_name", "malformed"):
        with pytest.raises(ValueError):
            prepare_conversion(
                paths, tmp_path, ConversionOptions(), CancellationToken()
            )
        assert not tuple(tmp_path.glob("Converted audio-*"))
        return
    plan = prepare_conversion(paths, tmp_path, ConversionOptions(), CancellationToken())
    if case == "changed":
        write_audio(source, pcm(5001))
    else:
        plan.directory.mkdir()
        (plan.directory / "user.txt").write_text("Leave intact")
    queue = EncodingQueue()
    try:
        with pytest.raises((ValueError, FileExistsError)):
            run_conversion(plan, queue, CancellationToken())
        assert not queue.snapshots()
        if case == "output_collision":
            assert (plan.directory / "user.txt").read_text() == "Leave intact"
    finally:
        queue.close()
