"""Actual ordering diagnostics survive reader publication and later overlap."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_overlap_reconfirmation_review import (
    AVAILABLE,
    CURRENT,
    PCM,
    PREVIOUS,
    SETTINGS,
    Replies,
    created,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryReport
from openaudiocopy.core.models.units import SampleRange, SectorAddress, SectorCount
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec


class OrderingReplies(Replies):
    def __init__(self, *, overlap: bool = False) -> None:
        super().__init__("clean")
        self.overlap = overlap

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        data = bytearray(block.pcm)
        # A 48-word displaced run followed by a compensating repetition.
        # Distinct transport responses carry the same correlated order error.
        damaged = self.requests == 5 if self.overlap else self.requests % 3 != 2
        first = (PREVIOUS.start + 110 - start * 588) * 4
        if damaged and first >= 0 and first + 96 <= len(data):
            data[first : first + 96] = (
                data[first + 2 : first + 96] + data[first + 94 : first + 96]
            )
        if self.overlap and 4 <= self.requests <= 6:
            current = (CURRENT.start + 100 - start * 588) * 4
            if 0 <= current < len(data):
                data[current] ^= 0x27
        return replace(block, pcm=bytes(data))


@pytest.mark.parametrize("after_publication", [False, True])
def test_generated_order_history_is_checkpointed_before_publication_and_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after_publication: bool
) -> None:
    session = OrderingReplies()
    _, saved, store, drive = created(tmp_path, session)
    reports: list[RecoveryReport] = []

    def checkpoint(report: RecoveryReport, effort: ReadEffort, seconds: float) -> None:
        reports.append(report)

    reader = SecureReader(
        session, drive.info, AVAILABLE, SETTINGS, saved=saved, checkpoint=checkpoint
    )
    publish = saved.replace_complete
    attempted = []

    def interrupt(source: SampleRange, data: bytes, cancel: CancellationToken) -> None:
        assert reports[-1].conflicting_order_ranges
        assert any(
            span.start <= PREVIOUS.start + 110 < span.end
            for span in reports[-1].conflicting_order_ranges
        )
        attempted.append(data)
        if after_publication:
            publish(source, data, cancel)
        raise OSError("Interrupted complete publication")

    monkeypatch.setattr(saved, "replace_complete", interrupt)
    with pytest.raises(OSError, match="Interrupted complete publication"):
        reader.read(SectorAddress(10), SectorCount(1), CancellationToken())
    assert len(attempted) == 1
    assert attempted[0] != PCM[10 * 2352 : 11 * 2352]
    assert session.requests == 16

    records = RecordCodec(SavedAudio, RecoveryReport)
    restored_report = records.decode(records.encode(reports[-1]), RecoveryReport)
    restored_audio = records.decode(records.encode(store.snapshot()), SavedAudio)
    reopened = SavedAudioStore(restored_audio)
    clean = Replies("clean")
    resumed = SecureReader(
        clean,
        drive.info,
        AVAILABLE,
        SETTINGS,
        saved=reopened.reading(ReadPass.COPY, 1),
    )
    result = resumed.read(SectorAddress(10), SectorCount(1), CancellationToken())

    assert result.pcm == attempted[0]
    assert clean.requests == 0
    assert (
        restored_report.conflicting_order_ranges
        == reader.report.conflicting_order_ranges
    )
    if not after_publication:
        # Before publication the due-check marker forces fresh reconstruction
        # of the retained originals, regenerating ordering evidence too.
        assert (
            resumed.report.conflicting_order_ranges
            == restored_report.conflicting_order_ranges
        )


def test_actual_later_overlap_retains_predecessor_order_history_before_next_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = OrderingReplies(overlap=True)
    _, saved, store, drive = created(tmp_path, session)
    reports: list[RecoveryReport] = []

    def checkpoint(report: RecoveryReport, effort: ReadEffort, seconds: float) -> None:
        reports.append(report)

    reader = SecureReader(
        session,
        drive.info,
        AVAILABLE,
        SETTINGS,
        saved=saved,
        checkpoint=checkpoint,
        block_sectors=SectorCount(1),
    )
    first = reader.read(SectorAddress(10), SectorCount(1), CancellationToken())
    assert first.pcm == PCM[10 * 2352 : 11 * 2352]
    assert not reader.report.conflicting_order_ranges
    publish = saved.replace_complete
    publications = []

    def check_publication(
        source: SampleRange, data: bytes, cancel: CancellationToken
    ) -> None:
        assert source == CURRENT
        assert any(
            span.start <= PREVIOUS.start + 110 < span.end
            for span in reports[-1].conflicting_order_ranges
        )
        publications.append(source)
        publish(source, data, cancel)

    monkeypatch.setattr(saved, "replace_complete", check_publication)
    second = reader.read(SectorAddress(11), SectorCount(1), CancellationToken())
    assert second.pcm == PCM[11 * 2352 : 12 * 2352]
    assert publications == [CURRENT]
    assert (
        saved.accepted(SectorAddress(10), SectorCount(1), CancellationToken())
        == first.pcm
    )
    assert any(
        span.start < CURRENT.start for span in reader.report.conflicting_order_ranges
    )
    codec = RecordCodec(SavedAudio, RecoveryReport)
    assert codec.decode(codec.encode(reader.report), RecoveryReport) == reader.report
    assert codec.decode(codec.encode(store.snapshot()), SavedAudio) == store.snapshot()
