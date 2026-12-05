"""A drive refusing reads past the disc's edges is not logged as a failure."""

import logging

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.acquisition import read_transfer

# How the drive refuses a read outside the disc: sense 05/21/00.
OUT_OF_RANGE = DeviceError(DeviceErrorCode.UNSUPPORTED, "SCSI sense 05/21/00")


class Refusing:
    def read_audio(self, *_args: object, **_kwargs: object) -> None:
        raise OUT_OF_RANGE

    read_edge_audio = read_audio


@pytest.mark.parametrize(("edge", "level"), [(True, "DEBUG"), (False, "WARNING")])
def test_only_refused_edge_reads_stay_quiet(
    caplog: pytest.LogCaptureFixture, edge: bool, level: str
) -> None:
    caplog.set_level(logging.DEBUG, logger="openaudiocopy.devices.hardware.acquisition")

    with pytest.raises(DeviceError):
        read_transfer(
            Refusing(),  # type: ignore[arg-type]
            SectorAddress(-2 if edge else 100),
            SectorCount(20),
            CancellationToken(),
            bypass_cache=False,
            c2=False,
            edge=edge,
        )

    (failed,) = [r for r in caplog.records if "read failed" in r.getMessage()]
    assert failed.levelname == level
