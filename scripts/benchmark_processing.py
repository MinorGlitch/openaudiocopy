"""Bounded PCM gain/fade timings against readable scalar arithmetic."""

import argparse
import statistics
import struct
import time

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.normalization import NormalizationGain
from openaudiocopy.core.models.processing import FadeSettings, PcmProcessing
from openaudiocopy.core.models.units import SampleFrameCount
from openaudiocopy.core.pcm import processing


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, choices=range(1, 61), default=3)
    parser.add_argument("--repetitions", type=int, choices=range(1, 11), default=5)
    parser.add_argument("--reference", action="store_true")
    args = parser.parse_args()
    if args.reference:
        from openaudiocopy_kernels import reference

        processing.pcm_gain = reference.pcm_gain
        processing.pcm_fade = reference.pcm_fade

    frames = SampleFrameCount(args.seconds * 44100)
    pcm = struct.pack("<hh", -1234, 5678) * frames
    blocks = [pcm[p : p + 16384 * 4] for p in range(0, len(pcm), 16384 * 4)]
    gain = NormalizationGain(numerator=32111, denominator=5678)
    fade = SampleFrameCount(frames * 2 // 3)
    print(f"{args.seconds}s PCM; {'scalar' if args.reference else 'native'} arithmetic")
    for name in ("Normalization gain", "Overlapping fades"):
        times = []
        for _ in range(args.repetitions):
            token = CancellationToken()
            processor = processing.PcmProcessor(
                PcmProcessing(FadeSettings(fade, fade)), frames, token
            )
            before = time.perf_counter()
            for block in blocks:
                if name == "Normalization gain":
                    processing.apply_gain(block, gain, token)
                else:
                    processor.process(block)
            times.append(time.perf_counter() - before)
        median = statistics.median(times)
        print(f"{name}: {median:.6f}s; {args.seconds / median:.1f}x audio")


if __name__ == "__main__":
    main()
