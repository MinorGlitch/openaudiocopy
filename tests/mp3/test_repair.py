"""Repair retains measured codec results in both live and recovered publication."""

import json
from dataclasses import asdict
from pathlib import Path

import pytest
from extraction_jobs import saved_manifest
from test_ctdb_repair_integration import setup_repair

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.audiofiles.validation import check_audio
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.model import EncodingSnapshot, EncodingStatus
from openaudiocopy.encoding.mp3 import Mp3Adapter
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.outputs.manifest import album_rips

from .test_integration import MP3


def check_records(directory: Path, snapshots: tuple[EncodingSnapshot, ...]) -> dict:
    report = json.loads((directory / "repair.json").read_text())
    (manifest,) = (
        rip
        for path in directory.glob("*.json")
        if path.name != "repair.json"
        for rip in album_rips(path.read_bytes())
    )
    assert manifest["repair"] == report
    validations = {
        (item.request.preset.identifier, item.request.track_numbers): item.validation
        for item in snapshots
    }
    for output in report["outputs"]:
        if output["preset"] is None:
            continue
        validation = validations[(output["preset"], tuple(output["track_numbers"]))]
        assert validation is not None
        assert output["validation"] == asdict(validation)
        actual = check_audio(
            FileSource.inspect(directory / output["path"]), CancellationToken()
        )
        assert actual == validation.decoded
    return report


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_repair_returns_and_publishes_completed_validation(
    tmp_path: Path, mode: OutputMode
) -> None:
    proposal = setup_repair(
        tmp_path, mode, encodings=(OutputPreset(), MP3), keep_wave=True
    )
    directory = proposal.context.plan.output_directory
    original = saved_manifest(proposal.context.plan)
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3", workers=2)
    try:
        outcome = apply_repair(proposal, CancellationToken(), queue=queue)
        assert outcome.corrected_frames == 5
        report = check_records(directory, queue.snapshots())
        for output, saved in zip(outcome.outputs, report["outputs"], strict=True):
            if output.preset is not None:
                assert output.validation is not None
                assert asdict(output.validation) == saved["validation"]
        after = saved_manifest(proposal.context.plan)
        after.pop("repair")
        assert after == original
        assert not proposal.context.source.path.exists()
    finally:
        queue.close()


def test_repair_records_use_validation_after_queue_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = setup_repair(tmp_path, encodings=(OutputPreset(), MP3))
    database = tmp_path / "queue.sqlite3"
    queue = EncodingQueue(database=database, workers=1)
    resolve = Mp3Adapter.resolve
    calls = 0

    def unavailable(preset: OutputPreset, cancel: CancellationToken) -> EncoderIdentity:
        nonlocal calls
        calls += 1
        # One preparation call and one successful track precede this failure.
        if calls == 3:
            raise OSError("Encoder temporarily unavailable")
        return resolve(preset, cancel)

    monkeypatch.setattr(Mp3Adapter, "resolve", staticmethod(unavailable))
    try:
        with pytest.raises(ValueError, match="temporarily unavailable"):
            apply_repair(proposal, CancellationToken(), queue=queue)
        assert sum(t.status == EncodingStatus.COMPLETE for t in queue.snapshots()) == 3
        assert not (proposal.context.plan.output_directory / "repair.json").exists()
    finally:
        queue.close()
    monkeypatch.setattr(Mp3Adapter, "resolve", staticmethod(resolve))

    queue = EncodingQueue(database=database)
    try:
        for task in queue.snapshots():
            if task.status != EncodingStatus.COMPLETE or task.error:
                queue.retry(task.identifier)
        ids = tuple(t.identifier for t in queue.snapshots())
        finished = queue.wait(ids, CancellationToken())
        assert all(
            t.status == EncodingStatus.COMPLETE and not t.error for t in finished
        )
        check_records(proposal.context.plan.output_directory, finished)
        assert not proposal.context.source.path.exists()
        assert not tuple(proposal.context.plan.output_directory.glob(".repair-stage-*"))
    finally:
        queue.close()
