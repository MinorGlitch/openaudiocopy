"""Byte masks survive saved read histories with an explicit format boundary."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import LOW, drive

from openaudiocopy.core.c2 import valid_masks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import (
    ReadWork,
    SavedObservation,
    UnresolvedRead,
)
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.saved_audio import SavedAudioStore, validate_saved_audio
from openaudiocopy.persistence.records import RecordCodec


def test_masks_survive_save_and_reopen_without_losing_byte_positions(
    tmp_path: Path,
) -> None:
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(secure=replace(LOW, use_c2=True)),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    masks = bytes(index % 16 for index in range(588))
    block = ReadBlock(
        plan.layout.media_id, SectorAddress(0), bytes(2352), 1, True, masks
    )
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    token = CancellationToken()
    store.reading(ReadPass.COPY, 1).save_work(
        ReadWork(source=wanted, attempts=1), token
    )
    store.reading(ReadPass.COPY, 1).failed(
        UnresolvedRead(wanted, 1, (block,), (wanted,), recovering=True),
        token,
    )
    snapshot = store.snapshot()
    validate_saved_audio(snapshot, token)

    restored = (
        SavedAudioStore(snapshot)
        .reading(ReadPass.COPY, 1)
        .previous(
            wanted,
            plan.layout.media_id,
            token,
        )
    )

    assert restored is not None
    assert restored.observations[0].c2_masks == masks


def test_old_boolean_c2_record_fields_are_rejected() -> None:
    record = SavedObservation(SectorAddress(0), 0, 588, "a" * 64, "b" * 64)
    codec = RecordCodec(SavedObservation)
    old = codec.encode(record).replace('"c2_masks_sha256"', '"c2_sha256"')

    with pytest.raises(ValueError, match="Invalid saved record"):
        codec.decode(old, SavedObservation)


@pytest.mark.parametrize("invalid", [bytes([16]) * 588, bytes([255]) * 588, bytes(587)])
def test_invalid_masks_cannot_enter_saved_observations(
    tmp_path: Path, invalid: bytes
) -> None:
    source = drive()
    plan = make_plan(
        source.info, source.layout, [1], {}, tmp_path, ExtractionSettings()
    )
    store = SavedAudioStore.create(plan, tmp_path)
    block = ReadBlock(
        plan.layout.media_id, SectorAddress(0), bytes(2352), 1, True, invalid
    )
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))

    with pytest.raises(ValueError, match="C2 byte masks"):
        store.reading(ReadPass.COPY, 1).save_work(
            ReadWork(source=wanted, attempts=1), CancellationToken()
        )
        store.reading(ReadPass.COPY, 1).failed(
            UnresolvedRead(wanted, 1, (block,), (wanted,), recovering=True),
            CancellationToken(),
        )


def test_every_frame_mask_value_is_checked_inside_a_clean_packet() -> None:
    prefix = bytes(range(16)) * 32
    for value in range(256):
        masks = prefix + bytes([value]) + prefix
        assert valid_masks(masks, len(masks)) == (value < 16)
    assert valid_masks(b"", 0)
    assert not valid_masks(prefix, len(prefix) + 1)
