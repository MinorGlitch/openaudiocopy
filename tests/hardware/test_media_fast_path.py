"""Stable reads avoid discovery work without accepting replaced media or bad PCM."""

from collections import Counter
from typing import cast
from unittest.mock import Mock

import pytest
from support.native_harness import LinuxHarness, WindowsHarness
from support.scripted_drive import full_toc

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService, acquisition
from openaudiocopy.devices.hardware import session as hardware_session
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.linux.native import SG_IO
from openaudiocopy.devices.hardware.macos.backend import MacOSConnection
from openaudiocopy.devices.hardware.macos.ioctl import NativeCd as MacCd
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive
from openaudiocopy.devices.hardware.session import HardwareSession
from openaudiocopy.devices.hardware.windows.abi import CHECK_VERIFY, READ_TOC_EX
from openaudiocopy.devices.hardware.windows.presence import DevicePresence


def test_configured_linux_reads_keep_live_guards_without_toc_or_double_decode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = LinuxHarness()
    calls: Counter[int] = Counter()
    original = fixture.ioctl

    def ioctl(fd: int, command: int, argument: int | bytearray) -> int:
        calls[command] += 1
        return original(fd, command, argument)

    monkeypatch.setattr(fixture, "ioctl", ioctl)
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    drive = drive.with_read_features(
        CacheRule(CacheMethod.UNCACHED), SecureSettings(use_c2=True, bypass_cache=False)
    )
    with drive.open(drive.layout.media_id) as session:
        calls.clear()
        fixture.commands.clear()
        decode = Mock(wraps=acquisition.decode_audio)
        normalized = Mock(wraps=hardware_session.decode_audio)
        monkeypatch.setattr(acquisition, "decode_audio", decode)
        monkeypatch.setattr(hardware_session, "decode_audio", normalized)
        block = session.read(SectorAddress(0), SectorCount(1), token, c2=True)
        assert block.pcm == fixture.raw[:2352] and block.fresh
        assert [c[0] for c in fixture.commands] == [0xBE]
        assert calls[SG_IO] == 1 and sum(calls.values()) == 7
        decode.assert_not_called()
        assert normalized.call_count == 1
        assert block.c2_masks == b"\x08" + bytes(586) + b"\x01"

        fixture.after_read = fixture.change_media
        with pytest.raises(DeviceError) as caught:
            session.read(SectorAddress(0), SectorCount(1), token, c2=True)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED


def test_windows_native_presence_replaces_discovery_for_live_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = WindowsHarness()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    drive = drive.with_cache_rule(CacheRule(CacheMethod.UNCACHED))
    with drive.open(drive.layout.media_id) as session:
        reader = fixture.opened[-1]
        presence = Mock(spec=DevicePresence)
        reader._presence = cast(DevicePresence, presence)
        reader._discover = Mock(side_effect=AssertionError("Repeated discovery"))
        control = Mock(wraps=fixture.control)
        monkeypatch.setattr(fixture, "control", control)
        block = session.read(SectorAddress(0), SectorCount(1), token)
        assert block.pcm == fixture.raw[:2352] and block.fresh
        assert presence.check.call_count == 2
        commands = [call.args[1] for call in control.call_args_list]
        assert commands.count(CHECK_VERIFY) == 2
        assert READ_TOC_EX not in commands

        fixture.after_read = fixture.change_media
        with pytest.raises(DeviceError) as caught:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED


def test_mac_connection_keeps_live_presence_and_caches_only_toc() -> None:
    drive = RegistryDrive("macos:90", "Reader", "disk7", "200", "1.0")
    native = Mock(spec=MacCd)
    native.toc.return_value = full_toc()
    registry = Mock(side_effect=AssertionError("Repeated discovery"))
    check = Mock()
    connection = MacOSConnection(drive, native, registry, check)
    token = CancellationToken()
    snapshot = connection.media(token)
    check.reset_mock()
    for _ in range(20):
        assert connection.media(token) is snapshot
    assert check.call_count == 20
    native.toc.assert_called_once_with(token)
    registry.assert_not_called()

    check.side_effect = DeviceError(DeviceErrorCode.MEDIA_CHANGED, "Reinserted")
    with pytest.raises(DeviceError):
        connection.media(token)


def test_toc_capture_rejects_reinsertion_during_initial_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = LinuxHarness()
    reader = fixture.open(fixture.devices[0])
    original = reader.toc

    def toc(cancel: CancellationToken) -> bytes:
        data = original(cancel)
        fixture.change_media()
        return data

    monkeypatch.setattr(reader, "toc", toc)
    from openaudiocopy.devices.hardware.connection import SequentialConnection

    info = fixture.backend.discover(CancellationToken())[0].info
    connection = SequentialConnection(info, reader)
    with pytest.raises(DeviceError) as caught:
        connection.media(CancellationToken())
    assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert connection._snapshot is None
    connection.close()


def test_short_target_cannot_receive_fresh_acquisition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = LinuxHarness()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    drive = drive.with_cache_rule(CacheRule(CacheMethod.UNCACHED))
    with drive.open(drive.layout.media_id) as session:
        reader = fixture.opened[-1]
        monkeypatch.setattr(reader, "audio", lambda *args, **kwargs: bytes(2351))
        with pytest.raises(DeviceError) as caught:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.READ_FAILED
        assert cast(HardwareSession, session)._sequence == 0
