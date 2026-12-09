"""Disc metadata is bounded and tied to one live, exclusively owned medium."""

import ctypes
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from support.native_harness import (
    CATALOG,
    CD_TEXT,
    ISRC,
    LinuxMetadataHarness,
    MacOSMetadataHarness,
    WindowsMetadataHarness,
    identifier_response,
)
from support.scripted_drive import ScriptedBackend

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.macos.ioctl import CatalogRequest, IsrcRequest
from openaudiocopy.devices.hardware.mmc_metadata import (
    cd_text_size,
    decode_identifier,
    identifier_command,
    read_cd_text,
)
from openaudiocopy.devices.hardware.session import HardwareSession

type Harness = LinuxMetadataHarness | WindowsMetadataHarness | MacOSMetadataHarness


@pytest.fixture(
    params=[LinuxMetadataHarness, WindowsMetadataHarness, MacOSMetadataHarness]
)
def harness(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Harness:
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=lambda _: None),
    )
    return request.param()


def read(session: HardwareSession, operation: str, cancel: CancellationToken) -> object:
    if operation == "text":
        return session.read_cd_text(cancel)
    if operation == "catalog":
        return session.read_catalog(cancel)
    return session.read_isrc(2, cancel)


def test_metadata_passes_through_all_native_adapters(harness: Harness) -> None:
    token = CancellationToken()
    service = HardwareService(harness.backend)
    drive = service.load(service.discover(token)[0].info.identifier, token)
    with drive.inspect(token) as session:
        assert session.read_cd_text(token) == CD_TEXT
        assert session.read_catalog(token) == CATALOG
        assert session.read_isrc(2, token) == ISRC
        assert session.read_seconds == 0
    if isinstance(harness, WindowsMetadataHarness):
        assert harness.metadata.text_sizes == [8, 24]
    else:
        assert harness.metadata.text_sizes == [4, len(CD_TEXT)]
    assert harness.metadata.identifiers == [0, 2]


@pytest.mark.parametrize("operation", ["text", "catalog", "isrc"])
def test_metadata_rejects_changed_media_and_sticks(
    harness: Harness, operation: str
) -> None:
    token = CancellationToken()
    service = HardwareService(harness.backend)
    drive = service.load(service.discover(token)[0].info.identifier, token)
    with drive.inspect(token) as session:
        harness.metadata.after_metadata = harness.change_media
        with pytest.raises(DeviceError) as caught:
            read(session, operation, token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
        harness.metadata.after_metadata = lambda: None
        with pytest.raises(DeviceError) as caught:
            read(session, operation, token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED


@pytest.mark.parametrize("operation", ["text", "catalog", "isrc"])
@pytest.mark.parametrize("during", [False, True])
def test_metadata_cancellation_discards_results_and_releases_ownership(
    harness: Harness, operation: str, during: bool
) -> None:
    token = CancellationToken()
    service = HardwareService(harness.backend)
    drive = service.load(service.discover(token)[0].info.identifier, token)
    with drive.inspect(token) as session:
        if during:
            harness.metadata.after_metadata = token.cancel
        else:
            token.cancel()
        with pytest.raises(JobCancelled):
            read(session, operation, token)
    assert len(harness.metadata.text_sizes + harness.metadata.identifiers) == int(
        during
    )
    with drive.inspect(CancellationToken()):
        pass


@pytest.mark.parametrize("operation", ["text", "catalog", "isrc"])
def test_metadata_rejects_short_native_replies(
    harness: Harness, operation: str
) -> None:
    token = CancellationToken()
    service = HardwareService(harness.backend)
    drive = service.load(service.discover(token)[0].info.identifier, token)
    with drive.inspect(token) as session:
        harness.metadata.short = True
        with pytest.raises(DeviceError) as caught:
            read(session, operation, token)
        assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE
        harness.metadata.short = False
        assert read(session, operation, token) is not None


def test_identifier_absence_is_only_reported_with_explicit_validity(
    harness: Harness,
) -> None:
    token = CancellationToken()
    service = HardwareService(harness.backend)
    drive = service.load(service.discover(token)[0].info.identifier, token)
    harness.metadata.valid = False
    with drive.inspect(token) as session:
        for operation in ("catalog", "isrc"):
            if isinstance(harness, MacOSMetadataHarness):
                with pytest.raises(DeviceError) as caught:
                    read(session, operation, token)
                assert caught.value.code == DeviceErrorCode.READ_FAILED
                session.check_media(token)
            else:
                assert read(session, operation, token) is None


def test_unknown_isrc_track_is_rejected_before_native_access(harness: Harness) -> None:
    token = CancellationToken()
    service = HardwareService(harness.backend)
    drive = service.load(service.discover(token)[0].info.identifier, token)
    with drive.inspect(token) as session:
        with pytest.raises(DeviceError) as caught:
            session.read_isrc(3, token)
        assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE
    assert harness.metadata.identifiers == []


def test_metadata_respects_thread_ownership_read_lock_and_closed_session(
    harness: Harness,
) -> None:
    token = CancellationToken()
    service = HardwareService(harness.backend)
    drive = service.load(service.discover(token)[0].info.identifier, token)
    with drive.inspect(token) as session:
        with ThreadPoolExecutor(max_workers=1) as executor:
            with pytest.raises(DeviceError) as caught:
                executor.submit(session.read_catalog, token).result()
            assert caught.value.code == DeviceErrorCode.BUSY
        assert harness.metadata.identifiers == []

        def nested() -> None:
            with pytest.raises(DeviceError) as caught:
                session.read_isrc(1, token)
            assert caught.value.code == DeviceErrorCode.BUSY

        harness.metadata.after_metadata = nested
        assert session.read_catalog(token) == CATALOG
    with pytest.raises(DeviceError) as caught:
        session.read_catalog(token)
    assert caught.value.code == DeviceErrorCode.CLOSED


def test_missing_metadata_interface_is_unsupported() -> None:
    backend = ScriptedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.inspect(token) as session:
        with pytest.raises(DeviceError) as caught:
            session.read_catalog(token)
        assert caught.value.code == DeviceErrorCode.UNSUPPORTED
        session.check_media(token)


def test_darwin_identifier_abi_matches_installed_sdk() -> None:
    assert ctypes.sizeof(IsrcRequest) == ctypes.sizeof(CatalogRequest) == 16
    assert IsrcRequest.track.offset == 13
    assert IsrcRequest.reserved.offset == CatalogRequest.reserved.offset == 14


@pytest.mark.parametrize("track", [0, 100, -1, True])
def test_native_identifier_command_rejects_bad_track(track: int) -> None:
    with pytest.raises(DeviceError) as caught:
        identifier_command(track)
    assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE


@pytest.mark.parametrize("field", ["length", "format", "track", "value", "non_ascii"])
def test_identifier_decoder_rejects_malformed_valid_response(field: str) -> None:
    data = bytearray(identifier_response(2))
    if field == "length":
        data[3] = 19
    elif field == "format":
        data[4] = 2
    elif field == "track":
        data[6] = 3
    elif field == "value":
        data[9] = ord("1")
    else:
        data[9] = 0xFF
    with pytest.raises(DeviceError) as caught:
        decode_identifier(bytes(data), track=2)
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("header", [b"", b"\0\1\0\0", b"\0\x13\0\0", b"\xff\xff\0\0"])
def test_cd_text_rejects_bad_allocation_lengths(header: bytes) -> None:
    with pytest.raises(DeviceError) as caught:
        cd_text_size(header)
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_cd_text_zero_packs_and_changed_header() -> None:
    assert (
        read_cd_text(
            lambda _size, _token: b"\0\2\0\0", CancellationToken(), command=None
        )
        == b"\0\2\0\0"
    )

    def changed(size: int, _token: CancellationToken) -> bytes:
        if size == 4:
            return CD_TEXT[:4]
        return CD_TEXT[:2] + b"\1\0" + CD_TEXT[4:]

    with pytest.raises(DeviceError) as caught:
        read_cd_text(changed, CancellationToken(), command=None)
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("trailing", [b"", b"x"])
def test_cd_text_rejects_short_or_excess_full_payload(trailing: bytes) -> None:
    def partial(size: int, _token: CancellationToken) -> bytes:
        if size == 4:
            return CD_TEXT[:4]
        return CD_TEXT[:-1] if not trailing else CD_TEXT + trailing

    with pytest.raises(DeviceError) as caught:
        read_cd_text(partial, CancellationToken(), command=None)
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_cd_text_cancellation_between_transfers_does_not_issue_second_command() -> None:
    token = CancellationToken()
    sizes: list[int] = []

    def header(size: int, _token: CancellationToken) -> bytes:
        sizes.append(size)
        token.cancel()
        return CD_TEXT[:4]

    with pytest.raises(JobCancelled):
        read_cd_text(header, token, command=None)
    assert sizes == [4]


def test_isrc_lowercase_normalizes_at_native_decoder_boundary() -> None:
    data = bytearray(identifier_response(2))
    data[9:21] = ISRC.lower().encode()
    assert decode_identifier(bytes(data), track=2) == ISRC
