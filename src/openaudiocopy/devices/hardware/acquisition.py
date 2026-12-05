"""Execute configured cache handling; recovery decisions remain in the core."""

import logging
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Literal

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
)
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .audio import decode_audio
from .cache import CachePlan, CachePlanner, CacheReadTiming, CacheRetry, SectorRead
from .capabilities import CacheMethod, CacheRule
from .interfaces import AudioTransfer, EdgeConnection, HardwareConnection
from .read_history import ReadHistory
from .scsi_sense import DeferredReadError, UnrecoveredReadError

logger = logging.getLogger(__name__)

# Clearing windows one acquisition may try before the command counts as failed.
CLEARING_WINDOWS = 3


def read_transfer(
    connection: HardwareConnection,
    start: SectorAddress,
    count: SectorCount,
    cancel: CancellationToken,
    *,
    bypass_cache: bool,
    c2: bool,
    edge: bool,
    purpose: Literal["audio", "cache"] = "audio",
) -> AudioTransfer:
    read = connection.read_audio
    # Geometry is authorized by the owning session (or displacement planner).
    # Known negative INDEX 00 audio also requires a signed native command.
    if edge or start < 0:
        if not isinstance(connection, EdgeConnection):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Adapter has no edge-read command"
            )
        read = connection.read_edge_audio
    details = {
        "read_purpose": purpose,
        "start_sector": start,
        "sector_count": count,
        "c2": c2,
    }
    logger.debug("Drive read started", extra={**details, "read_event": "started"})
    began = time.monotonic()
    try:
        transfer = read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
    except BaseException as error:
        code = (
            error.code.value if isinstance(error, DeviceError) else type(error).__name__
        )
        # A drive that cannot overread refuses reads past the disc's edges; its
        # caller reports that as no overread, so it is not a failure to warn of.
        refused_edge = (
            edge
            and isinstance(error, DeviceError)
            and error.code
            in (DeviceErrorCode.UNSUPPORTED, DeviceErrorCode.OUT_OF_RANGE)
        )
        warn = isinstance(error, DeviceError) and not refused_edge
        logger.log(
            logging.WARNING if warn else logging.DEBUG,
            "Drive %s read failed at sector %s (%s sectors): %s",
            purpose,
            start,
            count,
            error,
            extra={
                **details,
                "read_event": "failed",
                "elapsed_seconds": time.monotonic() - began,
                "error_code": code,
            },
        )
        raise
    logger.debug(
        "Drive read returned",
        extra={
            **details,
            "read_event": "returned",
            "elapsed_seconds": time.monotonic() - began,
            "response_bytes": len(transfer.data),
        },
    )
    return transfer


def record_audio_result(block: ReadBlock, seconds: float) -> ReadBlock:
    """Report validated acquisition cost and C2 evidence, never accept audio."""
    if logger.isEnabledFor(logging.DEBUG):
        marked = None
        if block.c2_masks is not None:
            marked = len(block.c2_masks) - block.c2_masks.count(0)
        logger.debug(
            "Drive audio validated",
            extra={
                "read_event": "audio_validated",
                "read_purpose": "audio",
                "start_sector": block.start,
                "sector_count": len(block.pcm) // 2352,
                "acquisition_id": block.acquisition_id,
                "fresh": block.fresh,
                "c2_marked_frames": marked,
                "acquisition_seconds": seconds,
            },
        )
    return block


def acquire(
    connection: HardwareConnection,
    layout: DiscLayout,
    rule: CacheRule,
    start: SectorAddress,
    count: SectorCount,
    cancel: CancellationToken,
    check_media: Callable[[CancellationToken], None],
    *,
    bypass_cache: bool,
    c2: bool,
    edge: bool = False,
    cache_planner: CachePlanner,
    history: ReadHistory | None,
    clock: Callable[[], float],
) -> AudioTransfer:
    """Read audio under a cache rule and say whether it is a new read.

    A drive that needs displacement gets a clearing window only when the
    session's own reading has not already evicted the audio.
    """
    target = SectorRead(start, count)
    fresh = rule.method == CacheMethod.UNCACHED
    if bypass_cache and history is not None:
        if history.needs_clearing(target):
            displace(
                connection,
                layout,
                rule,
                target,
                cancel,
                check_media,
                allow_edges=edge,
                cache_planner=cache_planner,
                history=history,
                clock=clock,
            )
        fresh = True

    cancel.check()
    try:
        transfer = read_transfer(
            connection, start, count, cancel, bypass_cache=False, c2=c2, edge=edge
        )
    except DeviceError:
        if history is not None:
            history.interrupted()
        raise
    if history is not None:
        history.completed(target, returned=True)

    cancel.check()
    # The owning session checks media and decodes the target once, before it
    # assigns an acquisition ID.
    return replace(transfer, fresh=fresh)


def displace(
    connection: HardwareConnection,
    layout: DiscLayout,
    rule: CacheRule,
    target: SectorRead,
    cancel: CancellationToken,
    check_media: Callable[[CancellationToken], None],
    *,
    allow_edges: bool = False,
    cache_planner: CachePlanner,
    history: ReadHistory,
    clock: Callable[[], float],
) -> None:
    """Clear the drive cache of the target before it is read.

    A clearing read that fails says nothing about the target. The planner
    learns from it, and the same acquisition clears another complete window.
    """
    for remaining in range(CLEARING_WINDOWS - 1, -1, -1):
        plan = cache_planner.plan(
            layout,
            target,
            rule,
            connection.info.max_read_sectors,
            allow_edges=allow_edges,
        )
        try:
            timings = _clear(
                connection,
                plan,
                target,
                cancel,
                check_media,
                clock,
                cache_planner=cache_planner,
                history=history,
            )
        except CachePreparationError:
            if not remaining:
                raise
            continue

        cancel.check()
        if plan.window is not None:
            cache_planner.completed(plan.window, timings)
        return


def _clear(
    connection: HardwareConnection,
    plan: CachePlan,
    target: SectorRead,
    cancel: CancellationToken,
    check_media: Callable[[CancellationToken], None],
    clock: Callable[[], float],
    *,
    cache_planner: CachePlanner,
    history: ReadHistory,
) -> tuple[CacheReadTiming, ...]:
    """Read one planned window completely; a successful prefix clears nothing."""
    if plan.window is not None:
        logger.debug(
            "Cache clearing planned",
            extra={
                "read_event": "cache_plan",
                "read_purpose": "cache",
                "start_sector": plan.window.start,
                "sector_count": plan.window.count,
                "target_start_sector": target.start,
                "target_sector_count": target.count,
                "clearing_commands": len(plan.reads),
                "known_readable_window": plan.known_readable,
                "estimated_clearing_seconds": plan.estimated_seconds,
            },
        )

    timings = []
    for read in plan.reads:
        cancel.check()
        transfer_finished = False
        try:
            began = clock()
            transfer = read_transfer(
                connection,
                read.start,
                read.count,
                cancel,
                bypass_cache=False,
                c2=False,
                edge=False,
                purpose="cache",
            )
            transfer_finished = True
            elapsed = clock() - began
            check_media(cancel)
            decode_audio(transfer, read.count, c2=False)
            timings.append(CacheReadTiming(read=read, seconds=elapsed))
            history.completed(read, returned=False)
        except DeviceError as error:
            history.interrupted()
            logger.warning(
                "Cache preparation failed at sector %s (%s sectors): %s",
                read.start,
                read.count,
                error,
                extra={
                    "read_event": "cache_preparation_failed",
                    "read_purpose": "cache",
                    "start_sector": read.start,
                    "sector_count": read.count,
                    "error_code": error.code.value,
                },
            )
            if error.code in (
                DeviceErrorCode.READ_FAILED,
                DeviceErrorCode.TIMEOUT,
            ):
                retry = CacheRetry.SMALLER_PACKET
                if not transfer_finished:
                    if error.code == DeviceErrorCode.TIMEOUT or isinstance(
                        error, UnrecoveredReadError
                    ):
                        retry = CacheRetry.DISTANT_WINDOW
                    elif isinstance(error, DeferredReadError):
                        retry = CacheRetry.DEFERRED_MEDIUM_ERROR
                cache_planner.failed(read, retry=retry)
                raise CachePreparationError(error, read.start, read.count) from error
            raise

    return tuple(timings)
