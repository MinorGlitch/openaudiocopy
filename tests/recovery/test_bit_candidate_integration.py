"""Subword candidates need independent coverage and preserve the raw alternative."""

import wave
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_accuraterip_extraction import RESPONSE, TOTAL, disc, pcm
from core.test_secure_alignment_and_windows import TransformSession
from core.test_secure_reader import LOW
from recovery.jobs import recover_job, start_job

from openaudiocopy.application.recovery import database
from openaudiocopy.application.recovery.candidates import CandidateAudio
from openaudiocopy.application.recovery.verification import CheckedCandidate
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SampleFrameOffset, SectorCount
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.persistence.records import RecordCodec


class BitDisagreementDrive:
    def __init__(
        self, frame: int, correction: int, pattern: str, *, c2: bool = False
    ) -> None:
        self.base = disc(correction)
        self.info, self.layout = self.base.info, self.base.layout
        self.frame = frame + correction
        self.pattern = pattern
        self.c2 = c2
        self.read_commands = 0

    @contextmanager
    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Generator[ReadSession]:
        hits = 0

        def changed(block: ReadBlock, call: int) -> ReadBlock:
            nonlocal hits
            self.read_commands += 1
            relative = self.frame - block.start * 588
            if not 0 <= relative < len(block.pcm) // 4:
                return block
            index = hits % 16
            hits += 1
            if self.pattern == "distributed":
                mask = 1 << (index % 4)
            else:
                # No intact value has a majority. The first representative is
                # correct; bit voting synthesizes the never-observed XOR1 value.
                mask = 0 if index == 0 else (3, 5, 9)[(index - 1) // 5]
            data = bytearray(block.pcm)
            data[relative * 4] ^= mask
            flags = None
            if self.c2:
                pointers = bytearray(len(block.pcm) // 4)
                pointers[relative] = 15
                flags = bytes(pointers)
            return replace(block, pcm=bytes(data), c2_masks=flags)

        with self.base.open(media_id, cancel=cancel) as session:
            yield TransformSession(session, changed)


@pytest.mark.parametrize("correction", [-113, 0, 113])
@pytest.mark.parametrize("pattern", ["distributed", "correct_representative"])
def test_verified_candidates_preserve_complementary_bits_and_correct_raw_audio(
    tmp_path: Path, correction: int, pattern: str
) -> None:
    _recover(
        tmp_path, frame=4000, correction=correction, pattern=pattern, expected=True
    )


@pytest.mark.parametrize("frame,c2", [(1000, False), (4000, True)])
def test_candidate_bits_cannot_replace_missing_coverage_or_c2_exclusions(
    tmp_path: Path, frame: int, c2: bool
) -> None:
    _recover(
        tmp_path,
        frame=frame,
        correction=0,
        pattern="distributed",
        expected=False,
        c2=c2,
    )


def _recover(
    tmp_path: Path,
    *,
    frame: int,
    correction: int,
    pattern: str,
    expected: bool,
    c2: bool = False,
) -> None:
    source = BitDisagreementDrive(frame, correction, pattern, c2=c2)
    local = tmp_path / "accuraterip.bin"
    local.write_bytes(RESPONSE)
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(32),
            read_mode=ReadMode.SECURE,
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
            secure=replace(LOW, use_c2=c2, align_reads=False),
        ),
        accuraterip_file=local,
    )
    token = CancellationToken()
    previous = start_job(plan, source, token)
    assert previous.phase == JobPhase.FAILED
    assert previous.saved_audio is not None
    saved_originals = previous.saved_audio.path.read_bytes()
    saved_path = previous.saved_audio.path
    copied = previous.tracks[0].pass_result(ReadPass.COPY)
    assert copied is not None
    assert not any(
        span.source.start <= frame + correction < span.source.end
        for span in copied.recovery.reconstructed_spans
    )
    codec = RecordCodec(JobResult)
    previous = codec.decode(codec.encode(previous), JobResult)
    before_recovery = source.read_commands
    collection_starts = []
    checks = []
    verify = database.check_candidate

    def measure_collection[**P](
        collect: Callable[P, CandidateAudio],
    ) -> Callable[P, CandidateAudio]:
        def measured(*args: P.args, **kwargs: P.kwargs) -> CandidateAudio:
            collection_starts.append(source.read_commands)
            return collect(*args, **kwargs)

        return measured

    def inspect(
        plan: ExtractionPlan,
        original: JobResult,
        candidate: CandidateAudio,
        accuraterip: AccurateRipProvider | None,
        ctdb: CTDBProvider | None,
        mode: FetchMode,
        cancel: CancellationToken,
    ) -> CheckedCandidate:
        assert saved_path.read_bytes()[: len(saved_originals)] == saved_originals
        checks.append(
            (source.read_commands, candidate.source.sha256, candidate.uncertain)
        )
        return verify(plan, original, candidate, accuraterip, ctdb, mode, cancel)

    with pytest.MonkeyPatch.context() as context:
        context.setattr(database, "check_candidate", inspect)
        context.setattr(
            database,
            "collect_candidates",
            measure_collection(database.collect_candidates),
        )
        result = recover_job(
            plan,
            source,
            token,
            lambda _: None,
            accuraterip=None,
            ctdb=None,
            mode=FetchMode.OFFLINE,
        ).result
    attempt = result.database_recovery[-1]
    assert attempt.completed == expected, attempt.detail
    assert any(span.start <= frame < span.end for span in attempt.uncertain)
    assert not any(
        span.source.start <= frame + correction < span.source.end
        for reading in attempt.reads
        for span in reading.recovery.reconstructed_spans
    )
    assert result.before_database_recovery is not None
    assert result.before_database_recovery.tracks == previous.tracks
    assert result.phase == JobPhase.FAILED
    # Collection reports measure each track after optional drive warm-up.
    # The verification snapshots below separately require zero refinement I/O.
    reported_commands = sum(read.read_commands for read in attempt.reads)
    assert len(collection_starts) == 1
    assert collection_starts[0] > before_recovery  # Mandatory disc identity reads.
    actual_commands = source.read_commands - collection_starts[0]
    if plan.settings.speed.spin_up:
        assert reported_commands < actual_commands
    else:
        assert reported_commands == actual_commands
    if expected:
        assert not saved_path.exists()
    else:
        assert saved_path.read_bytes()[: len(saved_originals)] == saved_originals
    if pattern == "correct_representative" or c2:
        assert len(checks) == 1
    else:
        assert len(checks) == 2
        assert checks[0][0] == checks[1][0]
        assert checks[0][1] != checks[1][1]
        assert checks[0][2] == checks[1][2]
    if expected:
        assert attempt.method == "AccurateRip"
        output = bytearray()
        for item in result.outputs:
            with wave.open(str(item.path)) as audio:
                output.extend(audio.readframes(audio.getnframes()))
        expected_pcm = bytearray(pcm(0, TOTAL))
        if correction > 0:
            expected_pcm[-correction * 4 :] = bytes(correction * 4)
        elif correction < 0:
            expected_pcm[: -correction * 4] = bytes(-correction * 4)
        assert output == expected_pcm
    else:
        assert result.outputs == previous.outputs
