"""Command acceptance and error-pointer usefulness are separate findings."""

from collections import Counter

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from ..capabilities import CacheRule
from .io import Samples
from .model import Finding, Outcome, unknown
from .stream import audio_targets


def _same_placement(reference: bytes, candidate: bytes) -> bool:
    original_frames = {
        reference[offset : offset + 4] for offset in range(0, len(reference), 4)
    }
    for offset in range(0, len(reference), 4):
        frame = candidate[offset : offset + 4]
        if frame != reference[offset : offset + 4] and frame in original_frames:
            # An original frame at another position may reflect an internal
            # omission/repetition, even when outer anchors still line up.
            return False
    matches = 0
    last = max(len(reference) - 1024, len(reference) // 2 + 256)
    for offset in (512, len(reference) // 2, last):
        anchor = reference[offset : offset + 256]
        if reference.find(anchor) != offset or reference.find(anchor, offset + 1) >= 0:
            continue
        found = candidate.find(anchor)
        if found < 0:
            continue
        if found != offset or candidate.find(anchor, found + 1) >= 0:
            return False
        matches += 1
    return matches >= 2


def detect_support(samples: Samples) -> Finding:
    try:
        samples.probe_targets(c2=True)
    except DeviceError as error:
        if error.code == DeviceErrorCode.UNSUPPORTED:
            return Finding(Outcome.NO, "The read path rejected C2 commands")
        if error.code == DeviceErrorCode.INVALID_RESPONSE:
            return unknown(f"C2 payload failed validation: {error}")
        raise
    return Finding(
        Outcome.YES, "Three reads returned complete PCM and C2 pointer payloads", 3
    )


def detect_reliability(
    samples: Samples, plain: CacheRule | None, c2: CacheRule | None
) -> Finding:
    if plain is None or c2 is None:
        return unknown(
            "C2 reliability needs independent reads in both PCM and C2 formats"
        )
    count = min(4, samples.maximum, plain.max_read_sectors, c2.max_read_sectors)
    differences = 0
    regions_with_errors = 0
    for target in audio_targets(samples):
        # This reference does not use C2 flags to decide which values are correct.
        refs = [samples.independent(target, count, plain).pcm for _ in range(5)]
        expected = bytearray()
        for offset in range(0, len(refs[0]), 4):
            value, votes = Counter(
                data[offset : offset + 4] for data in refs
            ).most_common(1)[0]
            if votes < 4:
                return unknown(
                    "No independent PCM reference agreement for C2 comparison"
                )
            expected.extend(value)
        if len({bytes(expected[i : i + 4]) for i in range(0, len(expected), 4)}) < 128:
            continue
        region_errors = 0
        for _ in range(5):
            observed = samples.independent(target, count, c2, c2=True)
            assert observed.flags is not None
            if not _same_placement(bytes(expected), observed.pcm):
                return unknown(
                    "C2 audio placement differs or cannot be established "
                    "against the reference"
                )
            if (
                len(observed.flags) - observed.flags.count(0)
                > len(observed.flags) // 10
            ):
                return unknown(
                    "Too many C2 flags to establish selective error reporting"
                )
            # A shift would confound pointer reliability with stream placement.
            for offset in range(0, len(expected), 4):
                if observed.pcm[offset : offset + 4] != expected[offset : offset + 4]:
                    differences += 1
                    region_errors += 1
                    mask = observed.flags[offset // 4]
                    if any(
                        observed.pcm[offset + byte] != expected[offset + byte]
                        and not mask & (8 >> byte)
                        for byte in range(4)
                    ):
                        return Finding(
                            Outcome.NO,
                            "C2 missed audio differences against independent reads",
                            differences,
                        )
        if region_errors:
            regions_with_errors += 1
    if differences < 8 or regions_with_errors < 2:
        return unknown(
            "No sufficient error-bearing audio; "
            "clean C2 reads do not establish reliability"
        )
    return Finding(
        Outcome.YES,
        "C2 covered observed audio differences in at least two regions. "
        "This is a bounded "
        "comparison, not a guarantee that every error will be flagged.",
        differences,
    )
