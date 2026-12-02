"""Index and range files use the same preset queue and lossless output validation."""

from pathlib import Path

import pytest
from support.audio import read_wave
from support.encoding import decode
from support.indexed_disc import PCM, indexed_drive, interval

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.metadata import read_metadata


@pytest.mark.parametrize("mode", [OutputMode.RANGE, OutputMode.INDICES])
def test_selected_files_through_multiple_encoders(
    tmp_path: Path, mode: OutputMode
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "First", 2: "Second"},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=mode,
        selection=interval(1, 11) if mode == OutputMode.RANGE else None,
        range_name="Excerpt",
        encodings=(
            OutputPreset(identifier="archive"),
            OutputPreset(identifier="portable", folder="Portable"),
        ),
        keep_wave=True,
        encoding_workers=2,
        tags=AudioTags(values=(("COMMENT", "A"), ("COMMENT", "B"))),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert not result.retained_audio
    waves = {o.source_filename: o for o in result.outputs if o.path.suffix == ".wav"}
    for output in result.outputs:
        if output.path.suffix != ".flac":
            continue
        assert decode(output.path) == read_wave(waves[output.source_filename].path)
        tags = read_metadata(output.path).tags
        assert ("COMMENT", "A") in tags and ("COMMENT", "B") in tags
        if mode == OutputMode.INDICES:
            file = next(
                f for f in plan.output.files if f.filename == output.source_filename
            )
            assert ("INDEX", f"{file.index_number:02d}") in tags
            assert ("TRACKNUMBER", str(file.spans[0].track_number)) in tags
    if mode == OutputMode.RANGE:
        # The first preset writes beside the range's WAV file, the second
        # in its own folder.
        assert {o.path.relative_to(tmp_path).as_posix() for o in result.outputs} == {
            "Excerpt.wav",
            "Excerpt.flac",
            "Portable/Excerpt.flac",
        }
        assert decode(tmp_path / "Excerpt.flac") == PCM[2352 : 11 * 2352]
