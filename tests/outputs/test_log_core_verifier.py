"""Independent reporting probes through the real extraction and codec pipeline."""

from collections.abc import Callable
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, TrackStatus
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter, encode_flac
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.outputs.report import result_text
from outputs.helpers import image_drive


@pytest.mark.parametrize(
    "mode", [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.INDICES]
)
@pytest.mark.parametrize("keep_wave", [False, True])
def test_one_failed_output_preset_cannot_be_reported_as_copy_ok(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: OutputMode,
    keep_wave: bool,
) -> None:
    def encode(
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> None:
        if preset.identifier == "fails":
            raise EncoderError("One requested preset failed")
        encode_flac(
            source, destination, expected, tags, preset, identity, cancel, progress
        )

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(encode))
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=mode,
        encodings=(OutputPreset(), OutputPreset(identifier="fails")),
        keep_wave=keep_wave,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.FAILED
    assert result.outputs and all(output.checked for output in result.outputs)
    assert all(output.preset in ("flac", None) for output in result.outputs)
    assert all(track.status == TrackStatus.FAILED for track in result.tracks)
    assert any(outcome.status == "Failed" for outcome in result.encodings)
    text = result_text(result)
    assert "Copy OK" not in text
