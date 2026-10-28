"""Compare complete proof results with the original per-frame implementation."""

import random
from array import array
from dataclasses import replace

import pytest
import secure_proof_reference as reference

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.secure import provenance
from openaudiocopy.core.extraction.secure.fragments import WordRead
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("limit", [0, 1, 3, 4096])
def test_proof_runs_preserve_values_votes_unknowns_and_span_limits(
    seed: int, limit: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(seed)
    frames = 240
    pcm = rng.randbytes(frames * 4)
    reads = tuple(WordRead(i + 1, 50, i, pcm, bytes(frames * 2)) for i in range(16))
    origins = [array("i", range(frames * 2)) for _ in reads]
    for read_index, read in enumerate(reads):
        flags = bytearray(read.flags)
        data = bytearray(read.pcm)
        for _ in range(60):
            frame = rng.randrange(frames)
            kind = rng.randrange(4)
            if kind == 0:
                flags[frame * 2] = 1
            elif kind == 1:
                data[frame * 4] ^= 4
            elif kind == 2:
                origins[read_index][frame * 2] = -2
            else:
                origins[read_index][frame * 2] = -3
        reads = (
            *reads[:read_index],
            replace(read, pcm=bytes(data), flags=bytes(flags)),
            *reads[read_index + 1 :],
        )
    monkeypatch.setattr(provenance, "MAX_PROVENANCE_SPANS", limit)
    monkeypatch.setattr(reference, "MAX_PROVENANCE_SPANS", limit)
    args = (
        frames * 2,
        origins,
        reads,
        0,
        SampleRange(SampleFramePosition(500), SampleFramePosition(500 + frames)),
        6,
        CancellationToken(),
    )
    assert provenance.prove_frames(
        *args, unplaced_reads=seed % 4
    ) == reference.prove_frames(*args, unplaced_reads=seed % 4)


def test_cancellation_still_interrupts_long_proof_runs() -> None:
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        provenance.prove_frames(
            2000,
            [],
            (),
            0,
            SampleRange(SampleFramePosition(0), SampleFramePosition(1000)),
            6,
            cancel,
        )


@pytest.mark.parametrize(
    "disruption", [None, "warning", "unknown", "different", "jump"]
)
@pytest.mark.parametrize("unplaced", [0, 15, 16])
@pytest.mark.parametrize("limit", [0, 1, 2, 4096])
def test_unanimous_batches_match_frame_proof(
    disruption: str | None,
    unplaced: int,
    limit: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(provenance, "MAX_PROVENANCE_SPANS", limit)
    monkeypatch.setattr(reference, "MAX_PROVENANCE_SPANS", limit)
    frames = 640
    pcm = random.Random(128).randbytes(frames * 4)
    reads = [WordRead(i, 3, i * 2, pcm, bytes(frames * 2)) for i in range(16)]
    origins = [array("i", range(frames * 2)) for _ in reads]
    if disruption == "warning":
        flags = bytearray(reads[0].flags)
        flags[512] = 1
        reads[0] = replace(reads[0], flags=bytes(flags))
    elif disruption == "unknown":
        origins[0][512] = -2
    elif disruption == "different":
        changed = bytearray(pcm)
        changed[1024] ^= 1
        reads[0] = replace(reads[0], pcm=bytes(changed))
    elif disruption == "jump":
        origins[0][512:514] = array("i", [516, 517])
    args = (
        frames * 2,
        origins,
        tuple(reads),
        0,
        SampleRange(SampleFramePosition(500), SampleFramePosition(500 + frames)),
        6,
        CancellationToken(),
    )
    assert provenance.prove_frames(
        *args, unplaced_reads=unplaced
    ) == reference.prove_frames(*args, unplaced_reads=unplaced)
