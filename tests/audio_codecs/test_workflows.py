from dataclasses import replace
from pathlib import Path

import pytest
from conversion.test_conversion import tagged_flac
from conversion.test_recovery import interrupt
from fixtures.ctdb.repair.helpers import ORIGINAL, damage
from outputs.helpers import image_drive
from rips.helpers import client

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.application.rips.model import RipInput
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.audiofiles.loudness import scan_file, tag_changes
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.codec import ValidationKind
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.id3 import grouped_tags
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.resources import FetchMode

from .helpers import decode, encode
from .test_adapters import ALAC, OPUS
from .test_metadata import repeated_tags


@pytest.mark.parametrize(
    "mode", [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.INDICES]
)
def test_virtual_extraction_and_cue_split_use_shared_pipeline(
    tmp_path: Path, mode: OutputMode
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        output_mode=mode,
        create_cue=mode != OutputMode.INDICES,
        encodings=(ALAC, OPUS),
        encoding_workers=2,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert {o.path.suffix for o in result.outputs} == {".m4a", ".opus"}
    assert not result.retained_audio
    for output in result.outputs:
        assert output.validation is not None
        assert len(decode(output.path)) == output.digest.frames * 4
        expected_kind = (
            ValidationKind.IDENTICAL_PCM
            if output.path.suffix == ".m4a"
            else ValidationKind.LOSSY_AUDIO
        )
        assert output.validation.kind == expected_kind
    for cue in result.cue_sheets:
        split = prepare_split(
            cue, tmp_path, SplitOptions(SplitMode.WITH_GAPS), CancellationToken()
        )
        completed = run_split(split, CancellationToken())
        assert completed.status == "Completed", completed.error


@pytest.mark.parametrize("preset", [ALAC, OPUS], ids=["alac", "opus"])
def test_conversion_replaygain_and_decompression(
    tmp_path: Path, preset: OutputPreset
) -> None:
    path = tmp_path / "input.flac"
    original_tags = tagged_flac(path)
    before = path.read_bytes()
    token = CancellationToken()
    selected = replace(preset, replay_gain=GainMode.TRACK)
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        plan = prepare_conversion(
            (path,), tmp_path, ConversionOptions((selected,)), token
        )
        result = run_conversion(plan, queue, token)
        assert result.status == "Completed", result.error
        (task,) = result.tasks
        output = task.request.destination
        expected_tags = tag_changes(output, scan_file(output, token).measurement).apply(
            original_tags
        )
        actual = read_file_metadata(output).tags
        assert grouped_tags(actual.values) == grouped_tags(expected_tags.values)
        assert actual.pictures == expected_tags.pictures
        source_pcm = decode(output)
        back = run_conversion(
            prepare_conversion(
                (output,), tmp_path, ConversionOptions((WAVE_OUTPUT,)), token
            ),
            queue,
            token,
        )
        assert back.status == "Completed", back.error
        assert decode(back.tasks[0].request.destination) == source_pcm
        assert path.read_bytes() == before
    finally:
        queue.close()
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        assert queue.snapshots()[0].validation == task.validation
    finally:
        queue.close()


@pytest.mark.parametrize("codec", ["alac", "opus"])
@pytest.mark.parametrize(
    "stage", ["decoding", "prepared", "linked", "completed", "state"]
)
def test_restart_retains_new_codec_validation(
    tmp_path: Path, codec: str, stage: str
) -> None:
    source = tmp_path / "original.flac"
    tagged_flac(source)
    before = source.read_bytes()
    directory = interrupt(tmp_path, stage, codec)
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        (task,) = queue.snapshots()
        queue.retry(task.identifier)
        (result,) = queue.wait((task.identifier,), CancellationToken())
        assert result.status == EncodingStatus.COMPLETE, result.error
        assert result.request.preset.codec == codec
        assert result.validation is not None
        assert (
            len(decode(result.request.destination))
            == result.request.source.digest.frames * 4
        )
        assert not list(directory.rglob(".encode-*"))
        assert source.read_bytes() == before
    finally:
        queue.close()


@pytest.mark.parametrize("tracks", [False, True])
def test_alac_saved_rip_repair_preserves_metadata_and_exact_audio(
    tmp_path: Path, tracks: bool
) -> None:
    bad = damage()
    tags = repeated_tags()
    if tracks:
        paths = (tmp_path / "1.m4a", tmp_path / "2.m4a")
        encode(paths[0], ALAC, bad[: 20 * 2352], tags)
        encode(paths[1], ALAC, bad[20 * 2352 :], tags)
        request = RipInput(paths, tracks_confirmed=True)
    else:
        paths = (tmp_path / "image.m4a",)
        encode(paths[0], ALAC, bad, tags)
        cue = tmp_path / "album.cue"
        cue.write_text(
            'FILE "image.m4a" WAVE\n TRACK 01 AUDIO\n  INDEX 01 00:00:00\n'
            " TRACK 02 AUDIO\n  INDEX 01 00:00:20\n"
        )
        request = RipInput((cue,))
    token = CancellationToken()
    store = RipStore(tmp_path / "rips.sqlite3")
    try:
        service = RipService(store, client(tmp_path))
        identifier = store.add(request)
        checked = service.check(identifier, FetchMode.ONLINE, token)
        assert checked is not None and checked.result.ctdb.status == "Mismatched"
        proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
        service.apply(identifier, proposal, FetchMode.OFFLINE, token)
        assert store.record(identifier)["status"] == "Repaired"
        assert b"".join(decode(p) for p in paths) == ORIGINAL
        for path in paths:
            actual = read_file_metadata(path).tags
            assert grouped_tags(actual.values) == grouped_tags(tags.values)
            assert actual.pictures == tags.pictures
    finally:
        store.close()
