"""Independent check of journaled CTDB repair across several output formats."""

from pathlib import Path

import pytest
from fixtures.ctdb.repair.helpers import ORIGINAL
from mp3.test_codec import decode
from test_ctdb_repair_integration import setup_repair

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.output import OutputMode

PRESETS = (OutputPreset(), OutputPreset(identifier="mp3", settings=Mp3Settings()))


@pytest.mark.parametrize("mode", (OutputMode.TRACKS, OutputMode.IMAGE))
def test_existing_repair_keeps_journaled_multiple_outputs_and_cleanup(
    tmp_path: Path, mode: OutputMode
) -> None:
    proposal = setup_repair(tmp_path, mode, encodings=PRESETS, keep_wave=True)
    result = proposal.context.original
    paths = {item.path for item in result.outputs}
    cues = {path: path.read_bytes() for path in result.cue_sheets}
    outcome = apply_repair(proposal, CancellationToken())
    assert {item.path for item in outcome.outputs} == paths
    assert all(path.exists() for path in paths)
    assert all(path.read_bytes() == content for path, content in cues.items())
    for suffix in (".wav", ".flac"):
        assert (
            b"".join(
                decode(item.path)
                for item in outcome.outputs
                if item.path.suffix == suffix
            )
            == ORIGINAL
        )
    assert all(
        item.validation is not None
        for item in outcome.outputs
        if item.preset is not None
    )
    assert not proposal.context.source.path.exists()
    assert outcome.retained_audio is None
    assert not list(proposal.context.plan.output_directory.glob(".repair-stage-*"))
