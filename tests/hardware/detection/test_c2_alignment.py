"""A change of read placement does not establish missed C2 errors."""

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.model import Outcome
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

from .fakes import DetectionBackend, DetectionConnection


class C2ShiftBackend(DetectionBackend):
    def __init__(self, shift: int | None) -> None:
        super().__init__()
        self.c2_shift = shift

    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> DetectionConnection:
        cancel.check()
        assert identifier == self.info.identifier
        connection = C2ShiftConnection(self)
        self.connections.append(connection)
        return connection


class C2ShiftConnection(DetectionConnection):
    def __init__(self, backend: C2ShiftBackend) -> None:
        super().__init__(backend)
        self.shifted_source = backend

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        result = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if not c2 or count != 4:
            return result

        # This command returns intact original audio at a different placement.
        # Zero error pointers are correct; there is no corrupted sample value.
        shift = self.shifted_source.c2_shift
        if shift is None:
            original = self.shifted_source.raw[start * 2352 : (start + count) * 2352]
            # Omit frame 400 and repeat frame 449. Anchors before and after this
            # region keep their positions even though its interior is displaced.
            pcm = original[:1600] + original[1604:1800] + original[1796:]
        else:
            offset = start * 2352 + shift * 4
            pcm = self.shifted_source.raw[offset : offset + count * 2352]
        data = b"".join(
            pcm[index * 2352 : (index + 1) * 2352] + bytes(294)
            for index in range(count)
        )
        return AudioTransfer(data, c2_pointers=True)


@pytest.mark.parametrize("shift", [-1, 1, None], ids=["early", "late", "discontinuity"])
def test_c2_placement_changes_do_not_become_false_reliability_failures(
    shift: int | None,
) -> None:
    backend = C2ShiftBackend(shift)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)

    assert result.accurate_stream.outcome == Outcome.YES
    assert result.c2_support.outcome == Outcome.YES
    assert result.c2_reliable.outcome == Outcome.INCONCLUSIVE
    assert all(connection.closed for connection in backend.connections)
