"""Deterministic policy comparison through the production secure reader.

The two historical policies belong to this experiment only. Every strategy uses
the same drive requests, PCM, freshness rules, acceptance code and retry budget.
"""

import random
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.speed_policy import RecoverySpeedPolicy, SpeedPolicy
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    DriveSpeed,
    SpeedEvaluation,
    SpeedReason,
    SpeedRequest,
    SpeedSettings,
)
from openaudiocopy.core.models.recovery import (
    ReadObservation,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)

INITIAL_RATE = 24 * CD_RATE_KBPS
DISCRETE_RATES = tuple(rate * CD_RATE_KBPS for rate in (1, 2, 4, 8, 16, 24))
NOMINAL_RATES = tuple(rate * CD_RATE_KBPS for rate in (*range(1, 7), *range(8, 25, 2)))
READ_SETUP_SECONDS = 0.003
QUERY_SECONDS = 0.012
SET_SECONDS = 0.070
BLOCK_SECTORS = 8


class FixedPolicy:
    """Previous OAC policy: pending new problems, 2/4 cadence, half speed."""

    def __init__(self, rate: int) -> None:
        self.current = self.ceiling = rate
        self.enabled = True
        self.evaluations: list[SpeedEvaluation] = []
        self.reductions = 0
        self.pending = False

    def observe(self, value: ReadObservation) -> SpeedRequest | None:
        if value.attempt == 1 or value.accepted:
            self.pending = False
        self.pending |= value.new_problem
        if (
            not self.enabled
            or not value.recovering
            or value.accepted
            or value.attempt >= value.limit
            or (value.attempt != 2 and value.attempt % 4)
        ):
            return None
        pending = self.pending
        self.pending = False
        if not pending or self.reductions >= 6 or self.current <= CD_RATE_KBPS:
            return None
        self.reductions += 1
        return SpeedRequest(
            requested_kbps=max(CD_RATE_KBPS, self.current // 2),
            expected_kbps=max(CD_RATE_KBPS, self.current // 2),
            reason=SpeedReason.RECOVERY,
            ceiling_kbps=self.ceiling,
            observation=value,
            trigger="fixed_checkpoint",
        )

    def applied(self, request: SpeedRequest, reported_kbps: int | None) -> bool:
        if reported_kbps is None or reported_kbps >= self.current:
            self.enabled = False
        else:
            self.current = reported_kbps
        return self.enabled

    def finish(self) -> None:
        pass


class EacInspiredPolicy:
    """Recovered scheduler transitions adapted to OAC's acceptance schedule.

    The fixture supplies an already known rate table. Enumeration is deliberately
    outside this experiment, giving this baseline that favorable assumption.
    """

    def __init__(self, rate: int, rates: tuple[int, ...], frames: int) -> None:
        self.rates = rates
        self.current = self.ceiling = max(i for i, r in enumerate(rates) if r <= rate)
        self.enabled = True
        self.evaluations: list[SpeedEvaluation] = []
        self.interval = 100 * FRAMES_PER_SECTOR
        self.next_ramp = frames
        self.end = frames
        self.trouble = 0

    def observe(self, value: ReadObservation) -> SpeedRequest | None:
        if not self.enabled:
            return None
        if value.accepted:
            # Applied after the preceding accepted packet, before the next one.
            if (
                value.source.end < self.end
                and value.source.end >= self.next_ramp
                and self.current < self.ceiling
            ):
                self.next_ramp = value.source.end + self.interval
                return self._request(self.current + 1, SpeedReason.ACCELERATION, value)
            return None
        if not value.recovering:
            return None
        initial = value.attempt == 2
        retry = value.attempt % 16 == 0 and value.attempt < value.limit
        if not initial and not retry:
            return None
        if initial:
            self.next_ramp = value.source.start + self.interval
        if self.current <= max(0, self.ceiling - 2):
            return None
        if initial:
            if self.current == self.ceiling:
                self.trouble += 1
                if self.trouble == 9:
                    self.trouble = 0
                    self.ceiling -= 1
                    self.interval = 100 * FRAMES_PER_SECTOR
            self.interval += 70 * FRAMES_PER_SECTOR
        return self._request(self.current - 1, SpeedReason.RECOVERY, value)

    def _request(
        self, index: int, reason: SpeedReason, value: ReadObservation
    ) -> SpeedRequest:
        return SpeedRequest(
            requested_kbps=self.rates[index],
            expected_kbps=self.rates[index],
            reason=reason,
            ceiling_kbps=self.rates[self.ceiling],
            observation=value,
            trigger="eac_scheduler_transition",
        )

    def applied(self, request: SpeedRequest, reported_kbps: int | None) -> bool:
        if reported_kbps is None or reported_kbps not in self.rates:
            self.enabled = False
            return False
        index = self.rates.index(reported_kbps)
        if index == self.current:
            self.enabled = False
        else:
            self.current = index
        return self.enabled

    def finish(self) -> None:
        pass


@dataclass(frozen=True)
class Case:
    name: str
    fault: str = "none"
    sectors: int = 800
    bad_sectors: tuple[int, ...] = (47,)
    cutoff: int = 8 * CD_RATE_KBPS
    quality: RecoveryQuality = RecoveryQuality.MEDIUM
    quantized: bool = False
    ignored: bool = False
    transient_failures: int = 1
    pcm_seed: int = 20261029
    packet_sectors: int | None = None


CASES = (
    Case("clean"),
    Case("isolated_error_long_clean", fault="transient_error"),
    Case("recurring_errors", fault="transient_error", bad_sectors=(47, 239, 431, 623)),
    Case(
        "recurring_speed_damage",
        fault="pcm",
        sectors=2800,
        bad_sectors=(47, 911, 1775, 2639),
    ),
    Case("minor_reduction_pcm", fault="pcm", cutoff=22 * CD_RATE_KBPS),
    Case("deep_reduction_pcm", fault="pcm"),
    Case("paired_variation_low", fault="paired", quality=RecoveryQuality.LOW),
    Case("quantized_pcm", fault="pcm", quantized=True),
    Case(
        "quantized_pcm_high", fault="pcm", quantized=True, quality=RecoveryQuality.HIGH
    ),
    Case("rate_read_errors", fault="read_error"),
    Case("short_rate_read_errors", fault="read_error", sectors=64),
    Case("rate_c2", fault="c2"),
    Case("rate_alignment", fault="alignment", quality=RecoveryQuality.HIGH),
    Case(
        "ordering_omission",
        fault="omission",
        sectors=96,
        bad_sectors=(0,),
        quality=RecoveryQuality.HIGH,
    ),
    Case("useful_reads_same_rate", fault="rotating_c2"),
    Case(
        "ignored_commands", fault="transient_error", ignored=True, transient_failures=2
    ),
    Case("cached_observations", fault="cached", sectors=96),
)


class SimulatedClock:
    def __init__(self) -> None:
        self.seconds = 0.0

    def __call__(self) -> float:
        return self.seconds

    def advance(self, seconds: float) -> None:
        self.seconds += seconds


@dataclass(frozen=True)
class Timing:
    read_setup_seconds: float = READ_SETUP_SECONDS
    query_seconds: float = QUERY_SECONDS
    set_seconds: float = SET_SECONDS


DEFAULT_TIMING = Timing()


class FixtureSession:
    allowed_read_speeds = None

    def __init__(self, case: Case, timing: Timing) -> None:
        self.case = case
        self.timing = timing
        self.clock = SimulatedClock()
        self.current = INITIAL_RATE
        self.layout = DiscLayout(
            media_id="speed-comparison",
            tracks=(DiscTrack(1, SectorAddress(0), SectorAddress(case.sectors)),),
            lead_out=SectorAddress(case.sectors),
        )
        self.info = DriveInfo(
            identifier="comparison:drive",
            name="Deterministic comparison drive",
            virtual=True,
            max_read_sectors=SectorCount(16),
            supports_c2=True,
            supports_fresh_reads=True,
        )
        self.pcm = random.Random(case.pcm_seed).randbytes(
            (case.sectors + 4) * SECTOR_BYTES
        )
        if case.fault == "omission":
            # A unique initial word establishes the start. Omitting it leaves
            # a repetitive prefix whose positional agreement cannot establish ordering.
            self.pcm = b"\x34\x76" + b"\x01\x02\x03\x04" * 64 + self.pcm[258:]
        self.read_commands = 0
        self.requested_sectors = 0
        self.set_commands = 0
        self.query_commands = 0
        self.visits: dict[tuple[int | None, int], int] = defaultdict(int)
        self.rate_trace: list[tuple[int | None, int]] = []

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        cancel.check()
        self.query_commands += 1
        self.clock.advance(self.timing.query_seconds)
        return DriveSpeed(current_kbps=self.current, maximum_kbps=INITIAL_RATE)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        cancel.check()
        self.set_commands += 1
        self.clock.advance(self.timing.set_seconds)
        if not self.case.ignored:
            if kbps is None:
                self.current = INITIAL_RATE
            elif self.case.quantized:
                self.current = max(r for r in DISCRETE_RATES if r <= kbps)
            else:
                self.current = kbps
        self.rate_trace.append((kbps, self.current))

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        cancel.check()
        assert not bypass_cache
        assert 0 <= start < start + count <= self.case.sectors
        self.read_commands += 1
        self.requested_sectors += count
        self.clock.advance(
            self.timing.read_setup_seconds
            + count * SECTOR_BYTES / (self.current * 1000)
        )
        data = bytearray(
            self.pcm[start * SECTOR_BYTES : (start + count) * SECTOR_BYTES]
        )
        flags = bytearray(count * FRAMES_PER_SECTOR) if c2 else None
        fresh = True
        for sector in self.case.bad_sectors:
            if not start <= sector < start + count:
                continue
            key = (sector, self.current if self.case.fault == "paired" else 0)
            self.visits[key] += 1
            visit = self.visits[key]
            active = self.current > self.case.cutoff
            if self.case.fault == "transient_error":
                active = visit <= self.case.transient_failures
            if self.case.fault in ("read_error", "transient_error") and active:
                raise DeviceError(DeviceErrorCode.READ_FAILED, "Authored read error")
            frame = (sector - start) * FRAMES_PER_SECTOR
            if self.case.fault in ("pcm", "paired") and active:
                variant = visit
                if self.case.fault == "paired" and self.current <= 12 * CD_RATE_KBPS:
                    variant = (visit + 1) // 2
                data[frame * 4 : frame * 4 + 4] = (
                    self.current * 100 + variant
                ).to_bytes(4, "little")
            if self.case.fault == "c2" and active:
                assert flags is not None
                flags[frame] = 0xF
            if self.case.fault == "rotating_c2" and visit <= 4:
                assert flags is not None
                flags[frame + visit] = 0xF
            if self.case.fault == "alignment" and active:
                shifted = start * SECTOR_BYTES + (2 * FRAMES_PER_SECTOR + 17) * 4
                data[:] = self.pcm[shifted : shifted + count * SECTOR_BYTES]
            if self.case.fault == "omission" and active and visit > 1:
                assert start == 0
                data[:] = self.pcm[2 : count * SECTOR_BYTES + 2]
            if self.case.fault == "cached":
                fresh = False
        return ReadBlock(
            media_id=self.layout.media_id,
            start=start,
            pcm=bytes(data),
            acquisition_id=self.read_commands if fresh else None,
            fresh=fresh,
            c2_masks=bytes(flags) if flags is not None else None,
        )


@dataclass(frozen=True)
class Measurement:
    case: str
    policy: str
    quality: str
    complete: bool
    exact_delivered_pcm: bool
    delivered_frames: int
    total_frames: int
    unresolved_frames: int
    missing_frames: int
    read_commands: int
    requested_sectors: int
    set_commands: int
    query_commands: int
    simulated_seconds: float
    cpu_seconds: float
    maximum_attempts: int
    read_errors: int
    c2_marked_frames: int
    alignment_rejections: int
    nonfresh_reads: int
    rate_trace: tuple[tuple[int | None, int], ...]
    recovery_rates: tuple[int, ...]
    failure: str | None

    def json(self) -> dict[str, object]:
        return asdict(self)


def policy_factory(
    name: str, case: Case
) -> Callable[[int, tuple[int, ...], bool], SpeedPolicy]:
    if name == "fixed":
        return lambda rate, _rates, _automatic: FixedPolicy(rate)
    if name == "eac_inspired":
        return lambda rate, rates, _automatic: EacInspiredPolicy(
            rate, rates, case.sectors * FRAMES_PER_SECTOR
        )
    if name == "adaptive":
        return RecoverySpeedPolicy
    raise ValueError(f"Unknown comparison policy: {name}")


def run_case(
    case: Case,
    policy: str,
    *,
    diagnostics_only: bool | None = None,
    timing: Timing = DEFAULT_TIMING,
) -> Measurement:
    session = FixtureSession(case, timing)
    token = CancellationToken()
    control = DriveControl(
        session,
        SpeedSettings(reduce_speed=diagnostics_only is None),
        lambda _: None,
        clock=session.clock,
        policy_factory=policy_factory(policy, case),
    )
    observations: list[ReadObservation] = []

    def observe(value: ReadObservation) -> bool | None:
        observations.append(value)
        if diagnostics_only is None:
            return control.observe(value, token)
        return None

    reader = SecureReader(
        session,
        session.info,
        SampleRange(
            SampleFramePosition(0),
            SampleFramePosition(case.sectors * FRAMES_PER_SECTOR),
        ),
        SecureSettings(
            quality=case.quality,
            align_reads=case.fault == "alignment",
            bypass_cache=False,
            use_c2=case.fault in ("c2", "rotating_c2"),
        ),
        can_reduce_speed=control.can_reduce_speed if diagnostics_only is None else None,
        observe=observe if diagnostics_only is not False else None,
        clock=session.clock,
    )
    output = bytearray()
    failure = None
    started = time.process_time()
    packet = case.packet_sectors or BLOCK_SECTORS
    try:
        control.prepare(token)
        for position in range(0, case.sectors, packet):
            count = min(packet, case.sectors - position)
            output.extend(
                reader.read(SectorAddress(position), SectorCount(count), token).pcm
            )
    except SecureReadError as error:
        failure = error.code.value
    finally:
        control.restore()
    cpu_seconds = time.process_time() - started
    total = case.sectors * FRAMES_PER_SECTOR
    delivered = len(output) // 4
    return Measurement(
        case=case.name,
        policy=policy,
        quality=case.quality.value,
        complete=delivered == total,
        exact_delivered_pcm=bytes(output) == session.pcm[: len(output)],
        delivered_frames=delivered,
        total_frames=total,
        unresolved_frames=sum(s.frames for s in reader.report.unresolved_ranges),
        missing_frames=total - delivered,
        read_commands=session.read_commands,
        requested_sectors=session.requested_sectors,
        set_commands=session.set_commands,
        query_commands=session.query_commands,
        simulated_seconds=session.clock.seconds,
        cpu_seconds=cpu_seconds,
        maximum_attempts=max((v.attempt for v in observations), default=0),
        read_errors=reader.report.read_errors,
        c2_marked_frames=reader.report.c2_marked_frames,
        alignment_rejections=reader.report.alignment_rejections,
        nonfresh_reads=reader.report.nonfresh_reads,
        rate_trace=tuple(session.rate_trace),
        recovery_rates=tuple(
            change.reported_kbps
            for change in control.report.changes
            if change.reason == SpeedReason.RECOVERY
            and change.reported_kbps is not None
        ),
        failure=failure,
    )


def compare(
    cases: tuple[Case, ...] = CASES, *, timing: Timing = DEFAULT_TIMING
) -> list[Measurement]:
    return [
        run_case(case, policy, timing=timing)
        for case in cases
        for policy in ("fixed", "eac_inspired", "adaptive")
    ]


def randomized_cases(seed: int, count: int) -> tuple[tuple[Case, Timing], ...]:
    """Replay varied faults, packet sizes and command costs from one saved seed."""
    rng = random.Random(seed)
    faults = (
        "none",
        "read_error",
        "pcm",
        "c2",
        "rotating_c2",
        "transient_error",
        "cached",
        "alignment",
        "omission",
        "paired",
    )
    result = []
    for number in range(count):
        fault = faults[number % len(faults)]
        sectors = rng.choice((32, 48, 64, 97, 160, 257, 480, 720))
        bad_count = rng.randint(1, 3)
        if fault == "omission":
            bad = (0,)
        elif fault == "paired":
            bad = (rng.randrange(10, sectors - 2),)
        else:
            bad = tuple(sorted(rng.sample(range(10, sectors - 2), bad_count)))

        case = Case(
            name=f"seed_{number}_{fault}",
            fault=fault,
            sectors=sectors,
            bad_sectors=bad,
            cutoff=rng.choice((1, 2, 3, 4, 6, 8, 10, 12, 16, 20, 22, 24))
            * CD_RATE_KBPS,
            # Keep the historical comparison scenarios stable as options grow.
            quality=rng.choice(
                (RecoveryQuality.LOW, RecoveryQuality.MEDIUM, RecoveryQuality.HIGH)
            ),
            quantized=rng.random() < 0.35,
            ignored=rng.random() < 0.08,
            transient_failures=rng.randint(1, 7),
            pcm_seed=seed + number,
            packet_sectors=rng.choice((1, 2, 4, 8, 16)),
        )
        timing = Timing(
            read_setup_seconds=rng.choice((0.001, 0.003, 0.01)),
            query_seconds=rng.choice((0.002, 0.012, 0.04)),
            set_seconds=rng.choice((0.01, 0.07, 0.2)),
        )
        result.append((case, timing))
    return tuple(result)
