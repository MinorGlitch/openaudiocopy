"""Emphasis follows pasted samples and survives supported CUE round trips."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.codecs import decode, encode, pcm
from support.grids import all_pairs

from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.application.editor.storage import PcmStorage
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.emphasis import cue_emphasis
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.editor.effects import Gain, render_effect
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import DeemphasisFilter
from openaudiocopy.core.pcm.emphasis_tags import with_emphasis
from openaudiocopy.core.playback.emphasis import stream_audible


def selection(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


@pytest.mark.parametrize("replaced_frames", [5999, 6000, 6001])
def test_untagged_paste_preserves_unknown_state_at_every_replacement_length(
    tmp_path: Path, replaced_frames: int
) -> None:
    cancel = CancellationToken()
    original = pcm(12000)
    incoming = pcm(6000)[::-1]
    source = tmp_path / "original.flac"
    encode(source, OutputPreset(), original, AudioTags((("PRE_EMPHASIS", "1"),)))
    document = open_document(source, cancel, working_directory=tmp_path)
    clipboard_storage = PcmStorage(tmp_path)
    clipboard = clipboard_storage.append((incoming,), 6000, cancel)
    assert clipboard.emphasis == ()

    before = document.snapshot
    end = 2000 + replaced_frames
    document.splice(selection(2000, end), clipboard, "Paste")
    edited = document.snapshot
    expected_pcm = original[:8000] + incoming + original[end * 4 :]
    expected_states = (
        EmphasisRegion(0, 2000, Emphasis.PRESENT),
        EmphasisRegion(2000, 8000, Emphasis.UNKNOWN),
        EmphasisRegion(8000, len(expected_pcm) // 4, Emphasis.PRESENT),
    )
    assert edited.emphasis == expected_states
    assert edited.read(0, edited.frames, cancel) == expected_pcm
    audible = bytearray()
    stream_audible(
        edited,
        (selection(0, edited.frames),),
        edited.emphasis,
        cancel,
        audible.extend,
    )
    assert audible == (
        DeemphasisFilter().process(original[:8000])
        + incoming
        + DeemphasisFilter().process(original[end * 4 :])
    )

    saved = save_audio(
        edited, document.metadata.tags, tmp_path / "pasted.flac", None, cancel
    )
    assert decode(saved.path) == expected_pcm
    assert FileSource.inspect(saved.path).emphasis_regions(cancel) == expected_states
    document.undo()
    assert document.snapshot is before
    document.redo()
    assert document.snapshot is edited


def test_audio_effect_keeps_explicit_emphasis_without_paste_inheritance(
    tmp_path: Path,
) -> None:
    cancel = CancellationToken()
    source = tmp_path / "mixed.flac"
    regions = (
        EmphasisRegion(0, 6000, Emphasis.PRESENT),
        EmphasisRegion(6000, 12000, Emphasis.ABSENT),
    )
    encode(source, OutputPreset(), pcm(12000), with_emphasis(AudioTags(), regions))
    document = open_document(source, cancel, working_directory=tmp_path)
    selected = selection(2000, 10000)
    effect = Gain(db=-3)
    edit = document.prepare(
        selected,
        render_effect(document.snapshot, selected, effect, cancel),
        selected.frames,
        "Gain",
        cancel,
        effect=effect,
    )
    document.commit(edit)
    assert document.snapshot.emphasis == regions


def mixed_cue(tmp_path: Path, state: Emphasis, *, mixed: bool = True) -> Path:
    regions = (EmphasisRegion(0, 5880, state),)
    if mixed:
        regions = (
            EmphasisRegion(0, 2940, state),
            EmphasisRegion(2940, 5880, Emphasis.ABSENT),
        )
    encode(
        tmp_path / "album.flac",
        OutputPreset(),
        pcm(5880),
        with_emphasis(AudioTags(), regions),
    )
    cue = tmp_path / "album.cue"
    cue.write_text(
        'FILE "album.flac" WAVE\n TRACK 01 AUDIO\n'
        " INDEX 01 00:00:00\n INDEX 02 00:00:05\n"
    )
    return cue


@pytest.mark.parametrize(
    ("mode", "state", "encodings"),
    all_pairs(
        list(SplitMode),
        [Emphasis.CONFLICT, Emphasis.UNKNOWN],
        [(), (OutputPreset(write_tags=False),)],
    ),
)
def test_mixed_unresolved_cue_refuses_untagged_export_before_writing(
    tmp_path: Path,
    mode: SplitMode,
    state: Emphasis,
    encodings: tuple[OutputPreset, ...],
) -> None:
    cue = mixed_cue(tmp_path, state)
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(ValueError, match="Pre-emphasis changes inside a CUE track"):
        prepare_split(
            cue,
            tmp_path,
            SplitOptions(mode, encodings=encodings),
            CancellationToken(),
        )
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize("mode", list(SplitMode))
@pytest.mark.parametrize("state", [Emphasis.CONFLICT, Emphasis.UNKNOWN])
def test_tagged_cue_roundtrip_keeps_unresolved_intervals_and_refuses_correction(
    tmp_path: Path, mode: SplitMode, state: Emphasis
) -> None:
    cancel = CancellationToken()
    cue = mixed_cue(tmp_path, state)
    options = SplitOptions(mode, encodings=(OutputPreset(),))
    first = prepare_split(cue, tmp_path, options, cancel)
    result = run_split(first, cancel)
    assert result.status == "Completed", result.error
    reopened = prepare_split(result.cue_sheets[0], tmp_path, options, cancel)
    assert tuple(m.emphasis for m in reopened.encoding.metadata) == tuple(
        m.emphasis for m in first.encoding.metadata
    )
    assert any(
        r.status == state for item in reopened.encoding.metadata for r in item.emphasis
    )
    corrected = prepare_split(
        result.cue_sheets[0],
        tmp_path,
        replace(options, encodings=(OutputPreset(deemphasis=True),)),
        cancel,
    )
    correction = run_split(corrected, cancel)
    assert correction.status == "Failed"
    assert "Resolve pre-emphasis" in correction.error


@pytest.mark.parametrize("mode", list(SplitMode))
@pytest.mark.parametrize("state", [Emphasis.CONFLICT, Emphasis.UNKNOWN])
def test_uniform_unresolved_state_survives_untagged_audio_with_cue(
    tmp_path: Path, mode: SplitMode, state: Emphasis
) -> None:
    cancel = CancellationToken()
    cue = mixed_cue(tmp_path, state, mixed=False)
    options = SplitOptions(mode)
    first = prepare_split(cue, tmp_path, options, cancel)
    result = run_split(first, cancel)
    assert result.status == "Completed", result.error
    assert f'REM PRE_EMPHASIS "{state.value}"' in result.cue_sheets[0].read_text()
    reopened = prepare_split(result.cue_sheets[0], tmp_path, options, cancel)
    assert tuple(m.emphasis for m in reopened.encoding.metadata) == tuple(
        m.emphasis for m in first.encoding.metadata
    )


@pytest.mark.parametrize(
    ("mode", "state", "compressed", "two_files"),
    all_pairs(
        list(SplitMode),
        [Emphasis.UNKNOWN, Emphasis.CONFLICT],
        [False, True],
        [False, True],
    ),
)
def test_track_boundary_uncertainty_survives_audio_and_cue_roundtrip(
    tmp_path: Path,
    mode: SplitMode,
    state: Emphasis,
    compressed: bool,
    two_files: bool,
) -> None:
    audio = pcm(11760)
    if two_files:
        encode(
            tmp_path / "one.flac",
            OutputPreset(),
            audio[:23520],
            AudioTags((("PRE_EMPHASIS", "0"),)),
        )
        encode(
            tmp_path / "two.flac",
            OutputPreset(),
            audio[23520:],
            AudioTags((("PRE_EMPHASIS", state.value),)),
        )
        text = (
            'FILE "one.flac" WAVE\n TRACK 01 AUDIO\n'
            " INDEX 01 00:00:00\n INDEX 02 00:00:05\n"
            'FILE "two.flac" WAVE\n TRACK 02 AUDIO\n'
            " INDEX 00 00:00:00\n INDEX 01 00:00:02\n INDEX 02 00:00:05\n"
        )
    else:
        encode(
            tmp_path / "image.flac",
            OutputPreset(),
            audio,
            AudioTags(
                (
                    (
                        "OAC_EMPHASIS_RANGES",
                        f'[[0,5880,"absent"],[5880,11760,"{state.value}"]]',
                    ),
                )
            ),
        )
        text = (
            'FILE "image.flac" WAVE\n TRACK 01 AUDIO\n'
            " INDEX 01 00:00:00\n INDEX 02 00:00:05\n"
            " TRACK 02 AUDIO\n INDEX 00 00:00:10\n"
            " INDEX 01 00:00:12\n INDEX 02 00:00:15\n"
        )
    cue = tmp_path / "album.cue"
    cue.write_text(text)
    cancel = CancellationToken()
    encodings = (OutputPreset(write_tags=False),) if compressed else ()
    options = SplitOptions(mode, encodings=encodings)
    prepared = prepare_split(cue, tmp_path, options, cancel)
    expected = tuple(item.emphasis for item in prepared.encoding.metadata)
    assert any(r.status == state for spans in expected for r in spans)
    result = run_split(prepared, cancel)
    assert result.status == "Completed", result.error
    assert result.cue_sheets
    assert f'REM PRE_EMPHASIS "{state.value}"' in result.cue_sheets[0].read_text()

    reopened = prepare_split(result.cue_sheets[0], tmp_path, options, cancel)
    assert tuple(item.emphasis for item in reopened.encoding.metadata) == expected
    second = run_split(reopened, cancel)
    assert second.status == "Completed", second.error
    assert [decode(item.path) for item in result.outputs] == [
        decode(item.path) for item in second.outputs
    ]

    correction = prepare_split(
        result.cue_sheets[0],
        tmp_path,
        SplitOptions(mode, encodings=(OutputPreset(deemphasis=True),)),
        cancel,
    )
    failed = run_split(correction, cancel)
    assert failed.status == "Failed"
    assert "Resolve pre-emphasis" in failed.error


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        ("", Emphasis.UNKNOWN),
        ("FLAGS PRE", Emphasis.PRESENT),
        ('REM PRE_EMPHASIS "0"', Emphasis.ABSENT),
        ('REM PRE_EMPHASIS "1"', Emphasis.PRESENT),
        ('REM PRE_EMPHASIS "conflict"', Emphasis.CONFLICT),
        ('REM DEEMPHASIS "50/15us"', Emphasis.CORRECTED),
    ],
)
def test_explicit_unknown_source_can_use_explicit_cue_declaration(
    declaration: str, expected: Emphasis
) -> None:
    cue = parse_cue(
        (
            'FILE "source.flac" WAVE\n TRACK 01 AUDIO\n '
            + declaration
            + "\n INDEX 01 00:00:00\n"
        ).encode()
    )
    _, regions = cue_emphasis(
        cue,
        {"source.flac": 5880},
        {"source.flac": AudioTags((("PRE_EMPHASIS", "unknown"),))},
    )
    assert regions == (EmphasisRegion(0, 5880, expected),)


def test_untagged_source_still_uses_cue_absence() -> None:
    cue = parse_cue(b'FILE "source.wav" WAVE\n TRACK 01 AUDIO\n INDEX 01 00:00:00\n')
    _, regions = cue_emphasis(cue, {"source.wav": 5880}, {"source.wav": AudioTags()})
    assert regions == (EmphasisRegion(0, 5880, Emphasis.ABSENT),)


@pytest.mark.parametrize("mode", [SplitMode.WITH_GAPS, SplitMode.WITHOUT_GAPS])
@pytest.mark.parametrize("retained", [Emphasis.UNKNOWN, Emphasis.ABSENT])
@pytest.mark.parametrize("compressed", [False, True])
def test_discarded_first_pregap_does_not_block_uniform_retained_audio(
    tmp_path: Path, mode: SplitMode, retained: Emphasis, compressed: bool
) -> None:
    discarded = Emphasis.ABSENT if retained == Emphasis.UNKNOWN else Emphasis.UNKNOWN
    source = tmp_path / "image.flac"
    audio = pcm(5880)
    encode(
        source,
        OutputPreset(),
        audio,
        AudioTags(
            (
                (
                    "OAC_EMPHASIS_RANGES",
                    f'[[0,2940,"{discarded.value}"],[2940,5880,"{retained.value}"]]',
                ),
            )
        ),
    )
    cue = tmp_path / "album.cue"
    cue.write_text(
        'FILE "image.flac" WAVE\n TRACK 01 AUDIO\n'
        " INDEX 00 00:00:00\n INDEX 01 00:00:05\n"
    )
    cancel = CancellationToken()
    encodings = (OutputPreset(write_tags=False),) if compressed else ()
    options = SplitOptions(mode, encodings=encodings)
    plan = prepare_split(cue, tmp_path, options, cancel)
    assert plan.encoding.metadata[0].emphasis == (EmphasisRegion(0, 2940, retained),)
    result = run_split(plan, cancel)
    assert result.status == "Completed", result.error
    assert decode(result.outputs[0].path) == audio[11760:]
    reopened = prepare_split(result.cue_sheets[0], tmp_path, options, cancel)
    assert reopened.encoding.metadata[0].emphasis == (
        EmphasisRegion(0, 2940, retained),
    )

    corrected = prepare_split(
        result.cue_sheets[0],
        tmp_path,
        SplitOptions(mode, encodings=(OutputPreset(deemphasis=True),)),
        cancel,
    )
    correction = run_split(corrected, cancel)
    if retained == Emphasis.UNKNOWN:
        assert correction.status == "Failed"
        assert "Resolve pre-emphasis" in correction.error
    else:
        assert correction.status == "Completed", correction.error
        assert decode(correction.outputs[0].path) == audio[11760:]
