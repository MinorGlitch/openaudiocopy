"""Measure sparse-fault recovery and gap statistics against scalar references."""

import argparse
import random
import statistics
import struct
import sys
import time
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.secure import reader as secure
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.pcm import silence
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive


def timed(operation: Callable[[], None], repetitions: int) -> float:
    samples = []
    for _ in range(repetitions):
        started = time.perf_counter()
        operation()
        samples.append(time.perf_counter() - started)
    return statistics.median(samples)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", action="store_true")
    parser.add_argument("--repetitions", type=int, choices=range(1, 11), default=5)
    args = parser.parse_args()
    reference_meter = None
    if args.reference:
        # Test-only scalar algorithms never enter an application runtime path.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
        from agreement_reference import compare_reads
        from silence_reference import SilenceMeter

        secure.compare_reads = compare_reads
        reference_meter = SilenceMeter

    pcm = random.Random(611).randbytes(128 * 2352)
    layout = DiscLayout(
        "reading-benchmark",
        (DiscTrack(1, SectorAddress(0), SectorAddress(128)),),
        SectorAddress(128),
    )

    def recover() -> None:
        source = VirtualDrive(
            layout,
            MemoryPcm(pcm),
            faults=(ReadFault(1, FaultKind.C2_ERROR, c2_masks=((100, 0xF),)),),
        )
        with source.open(layout.media_id) as session:
            reader = secure.SecureReader(
                session,
                source.info,
                SampleRange(SampleFramePosition(0), SampleFramePosition(128 * 588)),
                SecureSettings(RecoveryQuality.LOW, use_c2=True),
            )
            block = reader.read(SectorAddress(8), SectorCount(32), CancellationToken())
            assert block.pcm == pcm[8 * 2352 : 40 * 2352]
            assert reader.report.attempts == reader.report.independent_reads == 16
            assert not reader.report.unresolved_ranges

    frames = 30 * 44100
    chunk = 20 * 588
    audio = struct.pack("<hh", 1234, -2345) * chunk

    def measure() -> None:
        extent = SampleRange(SampleFramePosition(0), SampleFramePosition(frames))
        if reference_meter is None:
            meter = silence.SilenceMeter(extent)
        else:
            meter = reference_meter(extent)
        for start in range(0, frames, chunk):
            block = PcmBlock(
                SampleFramePosition(start),
                audio[: min(chunk, frames - start) * 4],
                True,
            )
            meter.update(block)
        result = meter.measurement()
        assert result.complete and result.silent_frames == 0 and result.peak == 2345
        assert result.first_sound == 0 and result.last_sound == frames - 1

    print("Scalar reference" if args.reference else "Optimized implementation")
    for label, operation in (
        ("Sparse C2 recovery", recover),
        ("30s gap audio", measure),
    ):
        seconds = timed(operation, args.repetitions)
        print(f"{label}: {seconds:.6f}s; exact independently expected result")


if __name__ == "__main__":
    main()
