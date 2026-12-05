"""Read-back reads a differing passage again; the report gives the speed written."""

import json
from pathlib import Path

from support.writing import wave_file

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WriteResult, WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import WriteOptions, WriteProgress, WriteStage
from openaudiocopy.core.writing.model import (
    AudioSlice,
    DiscProject,
    DiscTrack,
    plan_disc,
)
from openaudiocopy.core.writing.progress import AverageSpeed, speed_note
from openaudiocopy.demo.writing import (
    CONDITIONS,
    READ_GLITCH,
    SPEED_LOWERED,
    VirtualWriter,
)


class Clock:
    """The virtual recorder's time, without waiting for it."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float, cancel: CancellationToken) -> None:
        cancel.check()
        self.now += seconds


def burn(
    tmp_path: Path, condition: str, options: WriteOptions
) -> tuple[WriteResult, dict[str, object]]:
    token = CancellationToken()
    clock = Clock()
    backend = VirtualWriter(tmp_path / "recorder")
    backend.insert(condition, token)
    backend.pace = clock.advance
    service = WritingService(
        backend, tmp_path / "jobs", backend.load, backend.reserve, clock=clock
    )
    source = tmp_path / "audio.wav"
    wave_file(source, 20 * 44100)
    result = service.write(
        open_files((source,), token),
        backend.media,
        options,
        token,
        lambda _: None,
    )
    assert result.report is not None
    return result, json.loads(result.report.read_text())


def test_one_bad_read_is_read_again_and_the_disc_matches(tmp_path: Path) -> None:
    result, report = burn(tmp_path, READ_GLITCH, WriteOptions(verify=True))

    assert result.verification_status == "Matched"
    verified = result.verification
    assert verified is not None and verified.matched_on_reread
    # The first read is kept as it was read.
    assert verified.comparison.mismatched_frames == 1
    assert verified.still_differing_frames == 0
    assert verified.reread_sectors == 1
    assert (
        "The first read differed in 1 sample; read again, past the drive's cache, "
        "the disc matched." in result.notes
    )
    saved = report["result"]
    assert isinstance(saved, dict)
    assert saved["verification"]["comparison"]["mismatched_frames"] == 1
    assert saved["verification"]["reread_sectors"] == 1


def test_a_passage_that_differs_on_every_read_is_a_mismatch(tmp_path: Path) -> None:
    result, _ = burn(tmp_path, CONDITIONS[1], WriteOptions(verify=True))

    assert result.verification_status == "Mismatched"
    verified = result.verification
    assert verified is not None and not verified.matched_on_reread
    assert verified.still_differing_frames == 1
    assert verified.reread_sectors == 3
    assert "1 sample still differed after reading the passage 3 times." in (
        result.notes
    )


def test_a_recorder_slower_than_selected_is_reported(tmp_path: Path) -> None:
    result, report = burn(
        tmp_path, SPEED_LOWERED, WriteOptions(speed_kbps=2822, verify=False)
    )

    assert result.written
    assert report["write_speed"] == {"selected_kbps": 2822, "measured_kbps": 1764}
    assert (
        "The recorder wrote at about 10x; 16x was selected. It chose a slower "
        "speed for this disc." in result.notes
    )


def test_a_recorder_at_the_selected_speed_adds_no_note(tmp_path: Path) -> None:
    # The lowered recorder writes 8x as selected; only 10x and up are lowered.
    result, report = burn(
        tmp_path, SPEED_LOWERED, WriteOptions(speed_kbps=1411, verify=False)
    )

    assert result.written
    assert "write_speed" not in report
    assert not any("was selected" in note for note in result.notes)


def test_average_speed_leaves_out_the_lead_in_and_the_finish() -> None:
    silence = (AudioSlice(None, 0, 60 * 44100),)
    plan = plan_disc(DiscProject((DiscTrack(audio=silence),)))
    speed = AverageSpeed(plan)
    total = plan.lead_out - plan.session.program
    speed.add(0.0, WriteProgress(WriteStage.CHECKING))
    speed.add(5.0, WriteProgress(WriteStage.WRITING, 0, total))
    speed.add(11.0, WriteProgress(WriteStage.WRITING, total // 2, total))
    speed.add(17.0, WriteProgress(WriteStage.WRITING, total, total))
    speed.add(40.0, WriteProgress(WriteStage.FINALIZING))

    assert speed.speed is not None
    assert round(speed.speed, 1) == round(total / 12 / 75, 1)

    assert speed_note(0, 4.0) == ""
    assert speed_note(2822, 15.0) == ""
    assert speed_note(2822, 10.0).startswith("The recorder wrote at about 10x")
