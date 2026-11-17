"""Read neighboring samples for database checks without making output depend on them."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadSession
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.units import SampleFrameOffset, SampleRange, SectorCount
from openaudiocopy.core.verification.accuraterip.pressings import PressingChecksums

from .samples import read_samples
from .sequential import ShortReadError


def read_verification_context(
    session: ReadSession | None,
    checksum: PressingChecksums | None,
    requested: SampleRange,
    available: SampleRange,
    media_id: str,
    block_sectors: SectorCount,
    correction: SampleFrameOffset,
    cancel: CancellationToken,
) -> None:
    """These reads contribute only to complete database-checksum comparisons.

    They never enter the output, secure-reader history or repair source. Failure
    leaves their positions unknown; cancellation and lost media still propagate.
    """
    if session is None or checksum is None or not requested.frames:
        return

    try:
        for block in read_samples(
            session,
            requested,
            available,
            media_id,
            block_sectors,
            cancel,
            correction=correction,
            missing=MissingSamples.PAD_SILENCE,
        ):
            checksum.update(block.start, block.pcm, observed=block.observed)
    except ShortReadError:
        pass
    except DeviceError as error:
        if error.code not in (
            DeviceErrorCode.READ_FAILED,
            DeviceErrorCode.TIMEOUT,
            DeviceErrorCode.OUT_OF_RANGE,
            DeviceErrorCode.INVALID_RESPONSE,
            DeviceErrorCode.UNSUPPORTED,
        ):
            raise
    cancel.check()
