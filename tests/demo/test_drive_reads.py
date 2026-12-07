"""Simulated drives accept their own read commands and read their own reach
outside the tracks, through the ordinary hardware drive and session."""

from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.hidden_audio import discover_hidden_audio
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.edges import MIN_CD_LBA
from openaudiocopy.core.layout.subchannel import decode_position
from openaudiocopy.core.models.disc import TrackIndex
from openaudiocopy.core.models.read_command import (
    DEFAULT_METHOD,
    DENSITY_METHODS,
    MMC_METHODS,
    VENDOR_METHODS,
    AudioReading,
    ReadMethod,
)
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import DemoWorkspace, open_workspace
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.session import HardwareSession

STANDARD = (*MMC_METHODS, ReadMethod.READ_10)
SILENCE = bytes(2352)


def workspace_for(
    tmp_path: Path, scenario: Scenario, album: str = "zero"
) -> DemoWorkspace:
    return open_workspace(tmp_path / "workspace", album_by_key(album), scenario)


def with_whole_first_pregap(drive: HardwareDrive) -> HardwareDrive:
    """The drive's layout with INDEX 00 at sector -150, as discovery finds it."""
    first = drive.layout.tracks[0]
    indices = (TrackIndex(0, SectorAddress(MIN_CD_LBA)),) + tuple(
        index for index in first.indices if index.number != 0
    )
    first = replace(first, indices=indices, pregap_known=True)
    return drive.with_layout(
        replace(drive.layout, tracks=(first, *drive.layout.tracks[1:]))
    )


def program_audio(workspace: DemoWorkspace, start: int, count: int) -> bytes:
    return workspace.backend.source.read(
        SampleFramePosition(start * 588), SampleFrameCount(count * 588)
    )


def before_zero(
    session: HardwareSession, start: int, token: CancellationToken
) -> tuple[bytes, bytes]:
    """Subchannel and audio from a sector to sector zero, in drive-sized reads."""
    raw = bytearray()
    audio = bytearray()
    for chunk in range(start, 0, 64):
        address = SectorAddress(chunk)
        count = SectorCount(min(64, -chunk))
        raw += session.read_subchannel(address, count, token)
        audio += session.read_edge(address, count, token).pcm
    return bytes(raw), bytes(audio)


def refusal(error: pytest.ExceptionInfo[DeviceError]) -> DeviceErrorCode:
    return error.value.code


@pytest.mark.parametrize("method", STANDARD, ids=str)
def test_default_drive_reads_with_every_standard_method(
    tmp_path: Path, method: ReadMethod
) -> None:
    workspace = workspace_for(tmp_path, Scenario.CLEAN)
    drive = workspace.drive.with_audio_reading(AudioReading(method))
    token = CancellationToken()

    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, HardwareSession)
        assert session.read_method == method
        block = session.read(SectorAddress(0), SectorCount(2), token)

    assert block.pcm == program_audio(workspace, 0, 2)
    # A session asks for a method only when it is not the default one.
    requested = [] if method == DEFAULT_METHOD else [method]
    assert workspace.backend.method_requests == requested


@pytest.mark.parametrize("method", (*DENSITY_METHODS, *VENDOR_METHODS), ids=str)
def test_default_drive_refuses_density_and_vendor_methods(
    tmp_path: Path, method: ReadMethod
) -> None:
    workspace = workspace_for(tmp_path, Scenario.CLEAN)
    drive = workspace.drive.with_audio_reading(AudioReading(method))
    token = CancellationToken()

    opening = drive.open(drive.layout.media_id, cancel=token)
    with pytest.raises(DeviceError) as refused, opening:
        pass
    assert refusal(refused) == DeviceErrorCode.UNSUPPORTED

    # A refused method leaves the session reading as before.
    with workspace.drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, HardwareSession)
        with pytest.raises(DeviceError) as refused:
            session.use_read_method(method, token)
        assert refusal(refused) == DeviceErrorCode.UNSUPPORTED
        assert session.read_method == DEFAULT_METHOD
        block = session.read(SectorAddress(0), SectorCount(1), token)
    assert block.pcm == program_audio(workspace, 0, 1)


def test_older_drive_reads_only_after_a_density_method_is_chosen(
    tmp_path: Path,
) -> None:
    workspace = workspace_for(tmp_path, Scenario.DENSITY_ONLY)
    drive = workspace.drive
    token = CancellationToken()
    assert not drive.info.supports_c2
    assert (
        drive.identity
        != workspace_for(tmp_path / "default", Scenario.CLEAN).drive.identity
    )

    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, HardwareSession)
        with pytest.raises(DeviceError) as refused:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert refusal(refused) == DeviceErrorCode.UNSUPPORTED
        for method in STANDARD:
            with pytest.raises(DeviceError) as refused:
                session.use_read_method(method, token)
            assert refusal(refused) == DeviceErrorCode.UNSUPPORTED

        session.use_read_method(ReadMethod.DENSITY_1, token)
        block = session.read(SectorAddress(0), SectorCount(2), token)
    assert block.pcm == program_audio(workspace, 0, 2)

    chosen = drive.with_audio_reading(AudioReading(ReadMethod.DENSITY_3))
    with chosen.open(drive.layout.media_id, cancel=token) as session:
        block = session.read(SectorAddress(30), SectorCount(1), token)
    assert block.pcm == program_audio(workspace, 30, 1)


def test_default_drive_reads_the_whole_first_pregap_but_not_the_lead_out(
    tmp_path: Path,
) -> None:
    workspace = workspace_for(tmp_path, Scenario.CLEAN)
    drive = with_whole_first_pregap(workspace.drive)
    token = CancellationToken()

    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, HardwareSession)
        raw, audio = before_zero(session, MIN_CD_LBA, token)
        lead_out = drive.layout.lead_out
        with pytest.raises(DeviceError) as refused:
            session.read_edge(lead_out, SectorCount(1), token)

    positions = [decode_position(raw[at : at + 96]) for at in range(0, len(raw), 96)]
    assert all(
        position is not None and (position.track, position.index) == (1, 0)
        for position in positions
    )
    assert [position.absolute for position in positions if position] == list(
        range(MIN_CD_LBA, 0)
    )
    assert audio == SILENCE * 150
    assert refusal(refused) == DeviceErrorCode.OUT_OF_RANGE


def test_default_drive_finds_the_first_pregap_back_to_its_start(
    tmp_path: Path,
) -> None:
    workspace = workspace_for(tmp_path, Scenario.CLEAN, album="quick")

    found = discover_hidden_audio(workspace.drive, CancellationToken())

    assert found.discovery.reached_limit
    assert found.discovery.reason == ""
    assert found.drive.layout.tracks[0].pregap_start == MIN_CD_LBA
    # The TOC the drive reports is unchanged.
    assert found.drive.layout.toc_hash == workspace.drive.layout.toc_hash


def test_partial_pregap_drive_reads_back_to_sector_minus_100(
    tmp_path: Path,
) -> None:
    workspace = workspace_for(tmp_path, Scenario.PARTIAL_PREGAP)
    drive = with_whole_first_pregap(workspace.drive)
    token = CancellationToken()

    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, HardwareSession)
        raw, audio = before_zero(session, -100, token)
        with pytest.raises(DeviceError) as subchannel_refused:
            session.read_subchannel(SectorAddress(-101), SectorCount(1), token)
        with pytest.raises(DeviceError) as audio_refused:
            session.read_edge(SectorAddress(-101), SectorCount(1), token)

    assert len(raw) == 100 * 96
    assert audio == SILENCE * 100
    assert refusal(subchannel_refused) == DeviceErrorCode.OUT_OF_RANGE
    assert refusal(audio_refused) == DeviceErrorCode.OUT_OF_RANGE

    found = discover_hidden_audio(workspace.drive, token)
    assert found.drive.layout.tracks[0].pregap_start == -100
    assert not found.discovery.reached_limit
    assert found.discovery.reason == "The drive cannot read before sector -100"


def test_tracks_only_drive_reads_nothing_outside_the_tracks(tmp_path: Path) -> None:
    workspace = workspace_for(tmp_path, Scenario.TRACKS_ONLY)
    drive = workspace.drive
    token = CancellationToken()

    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, HardwareSession)
        with pytest.raises(DeviceError) as subchannel_refused:
            session.read_subchannel(SectorAddress(-1), SectorCount(1), token)
        with pytest.raises(DeviceError) as pregap_refused:
            session.read_edge(SectorAddress(-1), SectorCount(1), token)
        with pytest.raises(DeviceError) as lead_out_refused:
            session.read_edge(drive.layout.lead_out, SectorCount(1), token)

    assert refusal(subchannel_refused) == DeviceErrorCode.OUT_OF_RANGE
    assert refusal(pregap_refused) == DeviceErrorCode.OUT_OF_RANGE
    assert refusal(lead_out_refused) == DeviceErrorCode.OUT_OF_RANGE

    found = discover_hidden_audio(drive, token)
    assert found.discovery.reason == "The drive cannot read before sector 0"


def test_d8_drive_reads_past_the_lead_out_only_with_d8(tmp_path: Path) -> None:
    workspace = workspace_for(tmp_path, Scenario.LEAD_OUT_D8)
    token = CancellationToken()
    lead_out = workspace.drive.layout.lead_out

    with workspace.drive.open(workspace.drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        with pytest.raises(DeviceError) as refused:
            session.read_edge(lead_out, SectorCount(1), token)
        assert refusal(refused) == DeviceErrorCode.OUT_OF_RANGE
        for method in (ReadMethod.D4_10, ReadMethod.D4_12, ReadMethod.D5):
            with pytest.raises(DeviceError) as refused:
                session.use_read_method(method, token)
            assert refusal(refused) == DeviceErrorCode.UNSUPPORTED

    drive = workspace.drive.with_audio_reading(AudioReading(ReadMethod.D8))
    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, HardwareSession)
        assert session.read_method == ReadMethod.D8
        past = session.read_edge(SectorAddress(lead_out - 1), SectorCount(2), token)
        program = session.read(SectorAddress(0), SectorCount(1), token)
        # Only READ CD returns C2 error pointers.
        with pytest.raises(DeviceError) as refused:
            session.read(SectorAddress(0), SectorCount(1), token, c2=True)
        assert refusal(refused) == DeviceErrorCode.UNSUPPORTED

    assert past.pcm == program_audio(workspace, lead_out - 1, 1) + SILENCE
    assert program.pcm == program_audio(workspace, 0, 1)
