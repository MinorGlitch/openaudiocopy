"""Compare complete clean acquisition costs with each format's validated cache rule."""

from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.models.drive_speed import SpeedReason

from ..cache import audio_regions
from ..capabilities import CacheRule
from .io import InconclusiveDetection, Samples
from .model import ReadFormatTimings


def compare_read_formats(
    samples: Samples,
    control: DriveControl,
    pcm_rule: CacheRule,
    c2_rule: CacheRule,
) -> ReadFormatTimings:
    common = tuple(
        rate
        for rate in pcm_rule.tested_speeds or ()
        if rate in (c2_rule.tested_speeds or ())
    )
    if not common:
        raise InconclusiveDetection("No shared validated speed for format timing")
    speed = None if None in common else max(rate for rate in common if rate is not None)
    selected = control.set_speed(speed, SpeedReason.DISCOVERY, samples.cancel)
    if not selected.command_accepted or (
        speed is not None and selected.reported_kbps != speed
    ):
        raise InconclusiveDetection("The shared read speed could not be selected")

    return measure_read_formats(samples, pcm_rule, c2_rule, speed=speed)


def measure_read_formats(
    samples: Samples,
    pcm_rule: CacheRule,
    c2_rule: CacheRule,
    *,
    speed: int | None,
) -> ReadFormatTimings:
    packet = min(samples.maximum, pcm_rule.max_read_sectors, c2_rule.max_read_sectors)
    groups = samples.session.group_read_limit
    region = max(audio_regions(samples.session.layout), key=lambda item: item.count)
    extent = packet * groups
    if region.count < extent * 3:
        raise InconclusiveDetection("Not enough audio for paired format timing")
    positions = tuple(
        min(region.end - extent, region.start + region.count * part // 4)
        for part in (1, 2, 3)
    )

    def cycle(start: int, count: int, packets: int, *, c2: bool) -> tuple[bytes, float]:
        rule = c2_rule if c2 else pcm_rule
        previous = None
        # Give each format the same starting position and an already spinning
        # disc. This probe is not evidence; the timed cycle clears its cache.
        samples.read(start, count, c2=c2)
        began = samples.clock()
        for _ in range(1 if c2 else 2):
            samples.displace(start, count * packets, rule)
            parts = []
            for index in range(packets):
                observed = samples.read(start + index * count, count, c2=c2)
                if c2 and (observed.flags is None or any(observed.flags)):
                    raise InconclusiveDetection("Format timing needs clean C2 audio")
                parts.append(observed.pcm)
            pcm = b"".join(parts)
            if previous is not None and previous != pcm:
                raise InconclusiveDetection("Audio changed during format timing")
            previous = pcm
        elapsed = samples.clock() - began
        assert previous is not None
        return previous, elapsed

    timings: dict[tuple[bool, bool], list[float]] = {
        (c2, grouped): [] for c2 in (False, True) for grouped in (False, True)
    }
    for index, position in enumerate(positions):
        for grouped in (False, True):
            observed = {}
            for c2 in (False, True) if index % 2 == 0 else (True, False):
                pcm, seconds = cycle(
                    position,
                    packet if grouped else min(3, packet),
                    groups if grouped else 1,
                    c2=c2,
                )
                observed[c2] = pcm
                timings[c2, grouped].append(seconds)
            if observed[False] != observed[True]:
                raise InconclusiveDetection("PCM and C2 audio differed during timing")

    return ReadFormatTimings(
        pcm_single=tuple(timings[False, False]),
        c2_single=tuple(timings[True, False]),
        pcm_grouped=tuple(timings[False, True]),
        c2_grouped=tuple(timings[True, True]),
        packet_sectors=packet,
        group_packets=groups,
        speed=speed,
    )
