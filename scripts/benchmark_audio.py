"""Bounded, offline audio timings. No library, cache or output files are written."""

import argparse
import statistics
import time
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.pcm import accuraterip as ar_module
from openaudiocopy.core.pcm import peak as peak_module
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.core.verification.ctdb import accumulator as ctdb_module
from openaudiocopy.core.verification.ctdb.disc import CTDBDisc
from openaudiocopy.demo.backend import DemoBackend
from openaudiocopy.demo.catalog import album_by_key
from openaudiocopy.devices.hardware.session import HardwareSession


def measure(
    name: str,
    operation: Callable[[], None],
    seconds: int,
    repetitions: int,
) -> None:
    times = []
    for _ in range(repetitions):
        before = time.perf_counter()
        operation()
        times.append(time.perf_counter() - before)
    duration = statistics.median(times)
    print(f"{name:38} {duration:8.4f} s  {seconds / duration:9.1f}x audio", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--fast", action="store_true", help="Omit bulk demo latency")
    parser.add_argument(
        "--reference", action="store_true", help="Use Python arithmetic oracles"
    )
    args = parser.parse_args()
    if not 1 <= args.seconds <= 180 or not 1 <= args.repetitions <= 20:
        parser.error("Use 1–180 seconds and 1–20 repetitions")

    if args.reference:
        from openaudiocopy_kernels import reference

        # Benchmark-only selection. Production never silently switches algorithms.
        ar_module.accuraterip = reference.accuraterip
        peak_module.pcm_peak = reference.pcm_peak
        ctdb_module.Syndromes = reference.Syndromes  # type: ignore[bad-assignment]

    backend = DemoBackend(album_by_key("horizons"), fast=args.fast)
    cancel = CancellationToken()
    first = backend.layout.tracks[0].start + 750
    sectors = args.seconds * 75
    frames = SampleFrameCount(sectors * 588)
    pcm = backend.source.read(SampleFramePosition(first * 588), frames)
    chunks = [pcm[i : i + 32 * 2352] for i in range(0, len(pcm), 32 * 2352)]

    def hash_audio() -> None:
        hashes = PcmChecksums()
        for block in chunks:
            hashes.update(block)
        hashes.digest()

    def ar_audio() -> None:
        state = ar_module.AccurateRipChecksums(frames, first=True, last=True)
        for block in chunks:
            state.update(block)
        state.digest()

    def peak_audio() -> None:
        state = peak_module.PeakMeter()
        for block in chunks:
            state.update(block)

    def ctdb_audio() -> None:
        state = ctdb_module.CTDBAccumulator(CTDBDisc(0, (0,), sectors))
        position = 0
        for block in chunks:
            state.update(position, block, observed=True)
            position += len(block) // 4
        state.crc(0)
        state.syndrome(0)

    def pipeline() -> None:
        session = HardwareSession(
            backend.connect(backend.info.identifier, cancel),
            backend.layout,
            backend.snapshot,
            backend.info,
            None,
        )
        reader = SecureReader(
            session,
            backend.info,
            SampleRange(
                SampleFramePosition(300 * 588),
                SampleFramePosition(backend.layout.lead_out * 588),
            ),
            backend.read_features,
        )
        ar = ar_module.AccurateRipChecksums(frames, first=False, last=False)
        ctdb = ctdb_module.CTDBAccumulator(CTDBDisc(first, (0,), sectors))
        hashes = PcmChecksums()
        for position in range(first, first + sectors, 32):
            count = SectorCount(min(32, first + sectors - position))
            block = reader.read(SectorAddress(position), count, cancel).pcm
            ar.update(block)
            ctdb.update(position * 588, block, observed=True)
            hashes.update(block)
        assert reader.report.read_errors == 0
        ar.digest()
        ctdb.crc(0)
        ctdb.syndrome(0)
        hashes.digest()

    print(
        f"{args.seconds}s PCM, median of {args.repetitions}; "
        f"{'Python reference' if args.reference else 'native kernels'}, "
        f"{'fast' if args.fast else 'normal'} virtual timing.\n"
        "Combined timing includes secure acquisitions and checksums, "
        "excluding output, encoding, UI and final database matching."
    )
    for name, operation in (
        ("CRC32 + SHA256", hash_audio),
        ("Signed stereo peak", peak_audio),
        ("AccurateRip v1/v2", ar_audio),
        ("CTDB accumulation, 16 syndromes", ctdb_audio),
        ("Secure virtual reading + checksums", pipeline),
    ):
        measure(name, operation, args.seconds, args.repetitions)


if __name__ == "__main__":
    main()
