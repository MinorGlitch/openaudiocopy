"""Keep each retrieval method's calibration and partial position results separate."""

import time
from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .calibration import calibrate
from .discovery import discover_layout
from .interfaces import (
    DiscoveryProgress,
    InconclusiveLayout,
    LayoutDiscoveryResult,
    LayoutIssue,
    SubchannelSession,
)
from .retrieval import Retrieval
from .settings import GapMethod, GapSettings


def detect_layout(
    session: SubchannelSession,
    cancel: CancellationToken,
    *,
    settings: GapSettings | None = None,
    preferred: GapMethod | None = None,
    include_indices: bool = True,
    progress: Callable[[DiscoveryProgress], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    track_numbers: tuple[int, ...] | None = None,
) -> LayoutDiscoveryResult:
    cancel.check()
    settings = settings or GapSettings()
    selected = (
        set(track_numbers)
        if track_numbers is not None
        else {t.number for t in session.layout.tracks}
    )
    if not selected or not selected.issubset(t.number for t in session.layout.tracks):
        raise ValueError("Select existing tracks for gap discovery")
    if all(
        t.pregap_known and (not include_indices or t.indices_complete)
        for t in session.layout.tracks
        if t.number in selected
    ):
        return LayoutDiscoveryResult(session.layout)
    methods = (settings.method,)
    if settings.method == GapMethod.AUTO:
        methods = tuple(
            dict.fromkeys(
                m
                for m in (preferred, GapMethod.A, GapMethod.B, GapMethod.C)
                if m is not None and m != GapMethod.AUTO
            )
        )
    policy = settings.policy()
    deadline = clock() + policy.timeout_seconds
    remaining = policy.max_queries
    best: LayoutDiscoveryResult | None = None
    best_count = -1
    failures = []
    for method in methods:
        cancel.check()
        if remaining < 1 or clock() >= deadline:
            failures.append("Layout discovery reached its work limit")
            break
        retrieval = Retrieval(
            session,
            method,
            cancel,
            replace(policy, max_queries=remaining),
            clock=clock,
            deadline=deadline,
        )
        try:
            if progress is not None:
                progress(
                    DiscoveryProgress(session.layout.tracks[0].number, "Calibrating", 0)
                )
            calibrate(retrieval)
            result = discover_layout(
                session,
                cancel,
                progress,
                include_indices=include_indices,
                policy=policy,
                clock=clock,
                source=retrieval,
                track_numbers=track_numbers,
            )
        except InconclusiveLayout as error:
            failures.append(f"Method {method.upper()}: {error}")
            continue
        except DeviceError as error:
            if (
                error.code
                not in (
                    DeviceErrorCode.UNSUPPORTED,
                    DeviceErrorCode.PERMISSION_DENIED,
                )
                or settings.method != GapMethod.AUTO
            ):
                raise
            failures.append(f"Method {method.upper()}: {error}")
            continue
        finally:
            remaining -= retrieval.queries
        count = sum(
            int(t.pregap_known) + (int(t.indices_complete) if include_indices else 0)
            for t in result.layout.tracks
            if t.number in selected
        )
        if count > best_count:
            best = replace(result, method=method.value)
            best_count = count
        if all(
            t.pregap_known and (not include_indices or t.indices_complete)
            for t in result.layout.tracks
            if t.number in selected
        ):
            return replace(result, method=method.value)
    cancel.check()
    if best is not None:
        return best
    message = "; ".join(failures) or "No supported retrieval method"
    return LayoutDiscoveryResult(
        session.layout,
        tuple(
            LayoutIssue(t.number, message)
            for t in session.layout.tracks
            if t.number in selected
        ),
    )
