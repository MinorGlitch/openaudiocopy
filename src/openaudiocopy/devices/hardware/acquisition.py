"""Execute configured cache handling; recovery decisions remain in the core."""

from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .audio import decode_audio
from .cache import SectorRead, displacement_reads
from .capabilities import CacheMethod, CacheRule
from .contracts import AudioTransfer, HardwareConnection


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
) -> AudioTransfer:
    fresh = rule.method == CacheMethod.UNCACHED
    if bypass_cache and rule.method == CacheMethod.DISPLACE:
        reads = displacement_reads(
            layout, SectorRead(start, count), rule, connection.info.max_read_sectors
        )
        for read in reads:
            cancel.check()
            transfer = connection.read_audio(
                read.start, read.count, cancel, bypass_cache=False, c2=False
            )
            check_media(cancel)
            decode_audio(transfer, read.count, c2=False)
        fresh = True

    cancel.check()
    transfer = connection.read_audio(start, count, cancel, bypass_cache=False, c2=c2)
    cancel.check()
    # The owning session checks media and decodes the target once, before it
    # assigns an acquisition ID. Displacement transfers are validated above.
    # Completed displacement is relevant only to this acquisition. Never retain
    # a "cache flushed" flag for later requests or retry after a partial flush.
    return replace(transfer, fresh=fresh)
