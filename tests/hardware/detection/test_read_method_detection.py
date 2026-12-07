"""Autodetect read command, the lead-out command Detect Read Features may find,
and a session that reads past the lead-out with that command."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.detection import record_for
from support.scripted_drive import CachedBackend, ScriptedBackend, ScriptedConnection

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.read_command import (
    AudioReading,
    ReadCommand,
    ReadMethod,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.read_method import (
    TrialResult,
    detect_read_method,
)
from openaudiocopy.devices.hardware.detection.store import (
    CapabilityStore,
    decode,
    encode,
)
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.devices.hardware.session import HardwareSession


class TrySession:
    """A drive that answers some methods with audio and some with silence."""

    def __init__(
        self, answers: dict[ReadMethod, bytes | None], sectors: int = 3000
    ) -> None:
        self.answers = answers
        self.method = ReadMethod.MMC_1
        self.layout = DiscLayout(
            "disc",
            (DiscTrack(1, SectorAddress(0), SectorAddress(sectors)),),
            SectorAddress(sectors),
        )

    def use_read_method(self, method: ReadMethod, cancel: CancellationToken) -> None:
        if self.answers.get(method) is None:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "SCSI sense 05/20/00")
        self.method = method

    def read(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> ReadBlock:
        pcm = self.answers[self.method]
        assert pcm is not None
        return ReadBlock("disc", start, pcm * count, None, False, None)


SILENCE = bytes(2352)
AUDIO = b"\x01" * 2352


def test_autodetect_takes_the_first_command_that_reads_audio() -> None:
    session = TrySession(
        {ReadMethod.MMC_2: SILENCE, ReadMethod.MMC_3: AUDIO, ReadMethod.MMC_4: AUDIO}
    )
    candidates = ReadCommand.AUTODETECT.candidates(vendor=False)

    found = detect_read_method(session, candidates, CancellationToken())

    assert found.method == ReadMethod.MMC_3
    assert [trial.result for trial in found.trials] == [
        TrialResult.REFUSED,
        TrialResult.SILENCE,
        TrialResult.AUDIO,
    ]


def test_when_everything_is_silent_the_first_command_that_read_is_taken() -> None:
    session = TrySession({ReadMethod.READ_10: SILENCE, ReadMethod.MMC_4: SILENCE})
    candidates = ReadCommand.AUTODETECT.candidates(vendor=False)

    found = detect_read_method(session, candidates, CancellationToken())

    assert found.method == ReadMethod.MMC_4


def test_vendor_commands_are_tried_only_when_allowed() -> None:
    session = TrySession({ReadMethod.D8: AUDIO})

    without = detect_read_method(
        session, ReadCommand.AUTODETECT.candidates(vendor=False), CancellationToken()
    )
    allowed = detect_read_method(
        session, ReadCommand.AUTODETECT.candidates(vendor=True), CancellationToken()
    )

    assert without.method is None
    assert ReadMethod.D8 not in [trial.method for trial in without.trials]
    assert allowed.method == ReadMethod.D8


def test_a_short_disc_cannot_be_autodetected() -> None:
    session = TrySession({ReadMethod.MMC_1: AUDIO}, sectors=1999)

    with pytest.raises(DeviceError, match="2000 sectors"):
        detect_read_method(session, (ReadMethod.MMC_1,), CancellationToken())


def test_the_lead_out_command_is_saved_with_the_detection(tmp_path: Path) -> None:
    backend = CachedBackend()
    record = record_for(backend)
    record = replace(
        record, detection=replace(record.detection, lead_out_method=ReadMethod.D8)
    )

    store = CapabilityStore(tmp_path)
    store.save(record)

    assert store.load(backend.identity) == record
    assert decode(encode(record)) == record
    assert "[edges]" in next(tmp_path.glob("*.cfg")).read_text()


class MethodConnection(ScriptedConnection[ScriptedBackend]):
    def __init__(self, backend: ScriptedBackend) -> None:
        super().__init__(backend)
        self.methods: list[ReadMethod] = []

    def use_read_method(self, method: ReadMethod, cancel: CancellationToken) -> None:
        self.methods.append(method)

    def read_edge_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        # The lead-out holds digital silence on this scripted disc.
        return AudioTransfer(bytes(count * 2352))


class MethodBackend(ScriptedBackend):
    connection_class = MethodConnection


def test_a_session_reads_past_the_lead_out_with_its_own_command() -> None:
    backend = MethodBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_audio_reading(AudioReading(lead_out_method=ReadMethod.D8))

    with drive.open(drive.layout.media_id) as session:
        connection = backend.connections[-1]
        assert isinstance(connection, MethodConnection)
        assert isinstance(session, HardwareSession)
        lead_out = drive.layout.lead_out
        session.read(SectorAddress(0), SectorCount(2), token)
        assert connection.methods == []
        session.read_edge(SectorAddress(lead_out - 1), SectorCount(2), token)

    assert connection.methods == [ReadMethod.D8, ReadMethod.MMC_1]
