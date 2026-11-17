"""Partial recovery must keep the ordering established for the original packet."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_accuraterip_extraction import RESPONSE, TOTAL, disc, pcm
from core.test_secure_reader import LOW
from recovery.jobs import recover_job, start_job

from openaudiocopy.application.recovery import database
from openaudiocopy.application.recovery.candidates import CandidateAudio
from openaudiocopy.application.recovery.verification import CheckedCandidate
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.repair_audio import blocks


class _OmissionDrive:
    def __init__(self) -> None:
        self.base = disc()

    @property
    def info(self) -> DriveInfo:
        return self.base.info

    @property
    def layout(self) -> DiscLayout:
        return self.base.layout

    @contextmanager
    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Generator[ReadSession]:
        with self.base.open(media_id, cancel=cancel) as session:
            yield _OmissionSession(session)


class _OmissionSession:
    def __init__(self, base: ReadSession) -> None:
        self.base = base
        self.calls = 0

    @property
    def layout(self) -> DiscLayout:
        return self.base.layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = self.base.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        first = start * 588
        last = first + count * 588
        if first > 50 * 588 or last < 70 * 588:
            return block

        self.calls += 1
        data = block.pcm
        if self.calls > 1:
            # Fifteen reads omit different frames. Their suffixes all have the
            # same displacement, but the complete packet establishes its order.
            omitted = 50 * 588 + 50 + (self.calls % 8) * 30
            before = omitted - first
            data = data[: before * 4] + data[(before + 1) * 4 :] + pcm(last, last + 1)

        flags = bytearray(count * 588)
        flags[TOTAL - 2940 - 2 - first] = 0xF
        return replace(block, pcm=data, c2_masks=bytes(flags))


def test_database_recovery_keeps_ordered_suffix_outside_accuraterip_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _OmissionDrive()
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
            secure=replace(LOW, use_c2=True, align_reads=False),
        ),
        accuraterip_file=local,
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED
    assert previous.saved_audio is not None
    assert len(previous.saved_audio.attempts) == 1
    assert previous.saved_audio.attempts[0].attempts == 16

    checked = []
    verify = database.check_candidate

    def inspect_candidate(
        plan: ExtractionPlan,
        previous: JobResult,
        candidate: CandidateAudio,
        accuraterip: AccurateRipProvider | None,
        ctdb: CTDBProvider | None,
        mode: FetchMode,
        cancel: CancellationToken,
    ) -> CheckedCandidate:
        output = b"".join(block.pcm for block in blocks(candidate.source, cancel))
        # The original packet still establishes correct suffix coordinates.
        # Independent verification must additionally cover the order dispute.
        assert output == pcm(0, TOTAL)
        assert any(span.end > TOTAL - 2940 for span in candidate.uncertain)
        checked.append(candidate.source.sha256)
        return verify(plan, previous, candidate, accuraterip, ctdb, mode, cancel)

    monkeypatch.setattr(database, "check_candidate", inspect_candidate)

    result = recover_job(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        accuraterip=None,
        ctdb=None,
        mode=FetchMode.OFFLINE,
    ).result
    recovery = result.database_recovery[-1]
    assert checked == [recovery.source_sha256]
    assert not recovery.completed
    assert "did not confirm all uncertain audio" in recovery.detail
    assert result.outputs == previous.outputs
    assert any(span.end > TOTAL - 2940 for span in recovery.uncertain)
