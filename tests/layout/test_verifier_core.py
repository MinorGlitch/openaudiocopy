"""Independent discovery probes: non-position Q and varied exact geometry."""

import random

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.layout.discovery import discover_layout
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SectorAddress

from .fakes import QDisc, example, raw_packet, track


@pytest.mark.parametrize("adr", [2, 3])
def test_catalog_or_isrc_interior_probe_does_not_hide_valid_boundaries(
    adr: int,
) -> None:
    source = QDisc(example())
    source.filter = lambda address, packet: (
        raw_packet(bytes((adr,)) + bytes(9)) if address == 51 else packet
    )

    result = discover_layout(source, CancellationToken())

    assert result.complete
    assert result.layout == source.truth
    assert not result.issues


@pytest.mark.parametrize("seed", range(40))
def test_discovered_geometry_matches_independent_random_transition_table(
    seed: int,
) -> None:
    rng = random.Random(seed)
    starts = [rng.randrange(8)]
    for _ in range(3):
        starts.append(starts[-1] + rng.randrange(50, 500))

    tracks = []
    for number, (start, end) in enumerate(zip(starts, starts[1:], strict=False), 1):
        gap = start if number == 1 else rng.randrange(11)
        indices = [(1, start)]
        if gap:
            indices.insert(0, (0, start - gap))
        positions = sorted(rng.sample(range(start + 1, end - 11), 3))
        numbers = sorted(rng.sample(range(2, 15), 3))
        indices.extend(zip(numbers, positions, strict=True))
        tracks.append(track(number, start, end, *indices))
    truth = DiscLayout("generated-q", tuple(tracks), SectorAddress(starts[-1]))
    source = QDisc(truth)

    result = discover_layout(source, CancellationToken())

    assert result.complete
    assert result.layout == truth
    assert not result.issues
