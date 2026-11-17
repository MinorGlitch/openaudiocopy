"""Original matching fragments need not start on a 32-word sampling grid."""

import random
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import fragments, reconstruction
from openaudiocopy.core.extraction.secure.fragments import WordRead
from openaudiocopy.core.extraction.secure.start_alignment import StartAlignedReads
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive


def _observations() -> tuple[bytes, list[ReadBlock], SampleRange]:
    expected = random.Random(91367).randbytes(20 * 2352)
    faults = []
    for index in range(64):
        if index < 25:
            words = (1250,)
        elif index < 47:
            continue
        else:
            words = tuple(
                word
                for word in range(900, 1800, 4)
                if not (1201 <= word < 1236 or 1282 <= word < 1317)
            )
        faults.append(
            ReadFault(
                call=index + 1,
                kind=FaultKind.CORRUPT,
                corrupt_frames=tuple(5 * 588 + word // 2 for word in words),
                disc_relative=True,
            )
        )

    layout = DiscLayout(
        "offgrid-original-fragments",
        (DiscTrack(1, SectorAddress(0), SectorAddress(20)),),
        SectorAddress(20),
    )
    drive = VirtualDrive(layout, MemoryPcm(expected), faults=tuple(faults))
    cancel = CancellationToken()
    with drive.open(layout.media_id) as session:
        blocks = [
            session.read(SectorAddress(5), SectorCount(5), cancel, bypass_cache=True)
            for _ in range(64)
        ]

    wanted = SampleRange(SampleFramePosition(5 * 588), SampleFramePosition(9 * 588))
    return expected[wanted.start * 4 : wanted.end * 4], blocks, wanted


@pytest.mark.parametrize("reverse", (False, True))
def test_offgrid_fragments_supply_missing_original_votes(reverse: bool) -> None:
    expected, blocks, wanted = _observations()
    if reverse:
        blocks.reverse()
        blocks = [
            replace(block, acquisition_id=index + 1)
            for index, block in enumerate(blocks)
        ]
    originals = tuple(blocks)

    result = reconstruction.reconstruct(blocks, wanted, None, 6, CancellationToken())

    # Twenty-five reads disagree at frame625; twenty-two agree there. The other
    # seventeen have dense damage but retain two short matching islands. Their
    # original frame625 is needed for a strict majority, not a generated repair.
    assert result.ordering_required
    assert result.agreement.pcm == expected
    assert tuple(blocks) == originals
    assert len({block.acquisition_id for block in blocks}) == 64
    assert all(block.fresh for block in blocks)


def test_flagged_offgrid_fragments_cannot_establish_the_missing_positions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected, blocks, wanted = _observations()
    for index in range(47, 64):
        flags = bytearray(len(blocks[index].pcm) // 4)
        flags[600:620] = bytes([0xF]) * 20
        flags[640:660] = bytes([0xF]) * 20
        blocks[index] = replace(blocks[index], c2_masks=bytes(flags))

    # Other clean exact islands now recover the original frames despite these
    # flagged islands. Every reported source must still be clean and exact.
    complete = reconstruction.reconstruct(blocks, wanted, None, 6, CancellationToken())
    assert complete.agreement.pcm == expected
    originals = {block.acquisition_id: block for block in blocks}
    for span in complete.sources:
        first = (span.source.start - wanted.start) * 4
        selected = expected[first : first + span.source.frames * 4]
        for source in span.observations:
            block = originals[source.acquisition_id]
            assert (
                block.pcm[
                    source.word_offset * 2 : source.word_offset * 2 + len(selected)
                ]
                == selected
            )
            if block.c2_masks is not None:
                first_frame = source.word_offset // 2
                last_frame = (source.word_offset + span.source.frames * 2 + 1) // 2
                assert not any(block.c2_masks[first_frame:last_frame])

    # Isolate the off-grid bridge path: the flagged islands themselves cannot
    # supply the otherwise missing positions when other exact pieces are absent.
    monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    result = reconstruction.reconstruct(blocks, wanted, None, 6, CancellationToken())

    assert result.agreement.pcm is None
    assert any(span.start <= 625 < span.end for span in result.agreement.unresolved)
    assert all(
        part.pcm == expected[part.start * 4 : (part.start + part.frames) * 4]
        for part in result.agreement.confirmed
    )


def _complementary_observations() -> tuple[bytes, list[ReadBlock], SampleRange]:
    expected = random.Random(981).randbytes(5 * 2352)
    patterns = (
        (3, 3),
        (1, 6),
        (8, 0),
        (6, 1),
        (3, 1),
        (2, 4),
        (12, 12),
        (4, 4),
        (0, 2),
        (12, 4),
        (6, 1),
        (0, 12),
        (8, 6),
        (1, 2),
        (1, 2),
        (1, 3),
    )
    blocks = []
    for index, zones in enumerate(patterns):
        pcm = bytearray(expected)
        for start, pattern in zip((300, 1300), zones, strict=True):
            for cycle in range(12):
                for group in range(4):
                    if pattern & (1 << group):
                        for offset in (0, 2, 4):
                            frame = start + cycle * 24 + group * 6 + offset
                            pcm[frame * 4] ^= 1
        blocks.append(
            ReadBlock(
                media_id="complementary-original-fragments",
                start=SectorAddress(0),
                pcm=bytes(pcm),
                acquisition_id=index + 1,
                fresh=True,
            )
        )

    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(2352))
    return expected[: wanted.frames * 4], blocks, wanted


def test_lower_ranked_original_fills_positions_without_combining_output_fragments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Isolate complementary template placement. The shorter-piece mapper can
    # now finish this fixture with two templates; it has separate coverage.
    monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    expected, blocks, wanted = _complementary_observations()
    originals = tuple(blocks)
    assert all(
        sum(
            block.pcm[frame * 4 : frame * 4 + 4] == expected[frame * 4 : frame * 4 + 4]
            for block in blocks
        )
        >= 9
        for frame in range(wanted.frames)
    )
    calls = []
    reconstruct_aligned = reconstruction._reconstruct_aligned

    def record_attempt(
        blocks: list[ReadBlock],
        wanted: SampleRange,
        aligned: StartAlignedReads,
        required: int,
        cancel: CancellationToken,
        *,
        confirm_positioned: bool,
        prepare_candidate: bool = False,
    ) -> reconstruction._Attempt:
        attempt = reconstruct_aligned(
            blocks,
            wanted,
            aligned,
            required,
            cancel,
            confirm_positioned=confirm_positioned,
            prepare_candidate=prepare_candidate,
        )
        calls.append((aligned.reads[0].acquisition_id, attempt.result.agreement))
        return attempt

    monkeypatch.setattr(reconstruction, "_reconstruct_aligned", record_attempt)
    result = reconstruction.reconstruct(blocks, wanted, None, 6, CancellationToken())

    # All three original templates remain incomplete independently. Their maps
    # agree on original coordinates; revoting those positions recovers the PCM.
    assert [identifier for identifier, _ in calls] == [1, 6, 3]
    assert all(agreement.pcm is None for _, agreement in calls)
    assert result.agreement.pcm == expected
    assert tuple(blocks) == originals

    # The third original has fewer majority-supported fragments overall, but
    # supplies positions in the remaining holes. Restricting the search to the
    # globally best original cannot finish this case.
    rank_templates = reconstruction.rank_alternate_templates

    def best_original_only(
        reads: tuple[WordRead, ...],
        end_word: int,
        total_reads: int,
        required: int,
        cancel: CancellationToken,
    ) -> tuple[WordRead, ...]:
        return rank_templates(reads, end_word, total_reads, required, cancel)[:1]

    monkeypatch.setattr(reconstruction, "rank_alternate_templates", best_original_only)
    calls.clear()
    limited = reconstruction.reconstruct(blocks, wanted, None, 6, CancellationToken())

    assert [identifier for identifier, _ in calls] == [1, 6]
    assert limited.agreement.pcm is None
    # Keeping an earlier ordered prefix can reduce these holes, but the third
    # original is still needed to finish. Every accepted portion remains exact.
    assert limited.agreement.confirmed
    assert all(
        part.pcm == expected[part.start * 4 : (part.start + part.frames) * 4]
        for part in limited.agreement.confirmed
    )
