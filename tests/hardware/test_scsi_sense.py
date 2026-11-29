"""Only current, usable medium sense provides location evidence for a cache read."""

import pytest

from openaudiocopy.core.devices import DeviceErrorCode
from openaudiocopy.devices.hardware.macos.direct import _completion_error
from openaudiocopy.devices.hardware.scsi_sense import (
    DeferredReadError,
    UnrecoveredReadError,
    command_error,
)


@pytest.mark.parametrize(
    ("response", "current_medium"),
    [
        ("7000030000000006000000001105", True),
        ("7203110600000000", True),
        ("7100030000000006000000001105", False),
        ("7303110600000000", False),
        ("7000030000000000000000001105", False),
        ("72031105", False),
        ("7204110500000000", False),
        ("7203300000000000", False),
    ],
)
def test_unrecovered_read_requires_current_medium_sense(
    response: str, current_medium: bool
) -> None:
    sense = bytes.fromhex(response)
    mac = _completion_error((0, 2, 2, 0, sense, b""))
    assert mac is not None
    for error in (command_error(sense), mac):
        assert error.code == DeviceErrorCode.READ_FAILED
        assert isinstance(error, UnrecoveredReadError) is current_medium


@pytest.mark.parametrize(
    ("sense", "deferred"),
    [
        ("7100030000000006000000001105", True),
        ("7303110600000000", True),
        ("7100030000000000000000001105", False),
        ("73031105", False),
        ("7304110500000000", False),
        ("7203110600000000", False),
    ],
)
def test_deferred_medium_requires_usable_sense(sense: str, deferred: bool) -> None:
    raw = bytes.fromhex(sense)
    for error in (command_error(raw), _completion_error((0, 2, 2, 0, raw, b""))):
        assert isinstance(error, DeferredReadError) is deferred
