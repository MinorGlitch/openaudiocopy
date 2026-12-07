"""Native SCSI completion and MMC transfer checks without opening a drive."""

from collections.abc import Callable

import pytest
from support.scripted_drive import full_toc

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.macos.direct import (
    CommandReply,
    DirectCd,
    optical_error,
)


def success(data: bytes) -> CommandReply:
    return 0, 2, 0, len(data), b"", data


class NativeError(RuntimeError):
    def __init__(self, code: int) -> None:
        super().__init__("Native command failed")
        self.code = code


class ScriptedOwner:
    def __init__(self, *replies: CommandReply | RuntimeError) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[bytes, int, int]] = []
        self.media_unchanged = True
        self.cleanup_error: str | None = None
        self.after_command: Callable[[], None] = lambda: None
        self.close_calls = 0
        self.acquisitions: list[tuple[int, str]] = []
        self.acquire_error: RuntimeError | None = None
        self.after_acquire: Callable[[], None] = lambda: None
        self.cancelled: Callable[[], bool] | None = None

    def acquire(
        self,
        expected_media_id: int,
        bsd_name: str,
        cancelled: Callable[[], bool],
    ) -> None:
        self.acquisitions.append((expected_media_id, bsd_name))
        self.cancelled = cancelled
        self.after_acquire()
        if self.acquire_error is not None:
            raise self.acquire_error

    def command(self, cdb: bytes, capacity: int, timeout_ms: int) -> CommandReply:
        self.calls.append((cdb, capacity, timeout_ms))
        result = self.replies.pop(0)
        self.after_command()
        if isinstance(result, RuntimeError):
            raise result
        return result

    def close(self) -> int:
        self.close_calls += 1
        return 1234


def fixed_sense(key: int, asc: int = 0) -> bytes:
    result = bytearray(18)
    result[0], result[2], result[7], result[12] = 0x70, key, 10, asc
    return bytes(result)


def test_acquisition_forwards_identity_and_live_cancellation() -> None:
    owner = ScriptedOwner()
    token = CancellationToken()
    reader = DirectCd(owner)
    reader.acquire(400, "disk7", token)

    assert owner.acquisitions == [(400, "disk7")]
    assert owner.cancelled is not None
    assert not owner.cancelled()
    token.cancel()
    assert owner.cancelled()
    assert reader.close() == 1234


def test_cancelled_acquisition_preserves_verified_republished_media_id() -> None:
    owner = ScriptedOwner()
    owner.acquire_error = NativeError(0xE00002EB)
    token = CancellationToken()

    def settled_cleanup() -> None:
        token.cancel()
        # Native ownership has already closed, but close() retains its checked ID.
        owner.media_unchanged = False

    owner.after_acquire = settled_cleanup
    reader = DirectCd(owner)
    with pytest.raises(JobCancelled):
        reader.acquire(400, "disk7", token)
    assert reader.close() == reader.close() == 1234
    assert owner.close_calls == 1


def test_cancelled_token_does_not_start_acquisition() -> None:
    owner = ScriptedOwner()
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        DirectCd(owner).acquire(400, "disk7", token)
    assert not owner.acquisitions


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (0xE00002C5, DeviceErrorCode.BUSY),
        (0xE00002C1, DeviceErrorCode.PERMISSION_DENIED),
        (0xE00002EB, DeviceErrorCode.READ_FAILED),
        (0xE00002E4, DeviceErrorCode.MEDIA_CHANGED),
        (0xE00002C0, DeviceErrorCode.MEDIA_CHANGED),
    ],
)
def test_acquisition_maps_native_errors(code: int, expected: DeviceErrorCode) -> None:
    owner = ScriptedOwner()
    owner.acquire_error = NativeError(code)
    reader = DirectCd(owner)
    with pytest.raises(DeviceError) as caught:
        reader.acquire(400, "disk7", CancellationToken())
    assert caught.value.code == expected
    assert reader.media_unchanged == (expected != DeviceErrorCode.MEDIA_CHANGED)
    expected_media = None if expected == DeviceErrorCode.MEDIA_CHANGED else 1234
    assert reader.close() == expected_media
    assert owner.close_calls == 1


def test_acquisition_rejects_a_closed_owner_before_native_call() -> None:
    owner = ScriptedOwner()
    reader = DirectCd(owner)
    reader.close()
    with pytest.raises(DeviceError) as caught:
        reader.acquire(400, "disk7", CancellationToken())
    assert caught.value.code == DeviceErrorCode.CLOSED
    assert not owner.acquisitions


def test_program_audio_and_c2_use_sector_addresses_and_exact_records() -> None:
    pcm = bytes(range(256)) * 9 + bytes(48)
    pointers = bytes((3,)) * 294
    owner = ScriptedOwner(success(pcm), success((pcm + pointers) * 2))
    reader = DirectCd(owner)

    assert reader.audio(SectorAddress(900), SectorCount(1), CancellationToken()) == pcm
    assert (
        reader.audio(SectorAddress(901), SectorCount(2), CancellationToken(), c2=True)
        == (pcm + pointers) * 2
    )

    assert owner.calls == [
        (bytes.fromhex("BE 04 00 00 03 84 00 00 01 10 00 00"), 2352, 30000),
        (bytes.fromhex("BE 04 00 00 03 85 00 00 02 12 00 00"), 5292, 30000),
    ]


@pytest.mark.parametrize("c2", [False, True])
def test_edge_read_splits_at_zero_without_losing_sectors(c2: bool) -> None:
    stride = 2646 if c2 else 2352
    owner = ScriptedOwner(success(b"a" * stride), success(b"b" * (2 * stride)))
    actual = DirectCd(owner).edge_audio(
        SectorAddress(-1), SectorCount(3), CancellationToken(), c2=c2
    )

    assert actual == b"a" * stride + b"b" * (2 * stride)
    # Sector -1 is 00:01:74 to 00:02:00 in READ CD MSF; zero onwards is READ CD.
    assert owner.calls[0][0][:9] == bytes.fromhex("B9 04 00 00 01 4A 00 02 00")
    assert owner.calls[1][0][:9] == bytes.fromhex("BE 04 00 00 00 00 00 00 02")
    assert all(timeout == 30000 for _, _, timeout in owner.calls)


def test_raw_subchannel_keeps_each_sector_and_supports_data_tracks() -> None:
    first, second = b"q" * 96, b"r" * 96
    owner = ScriptedOwner(success(b"a" * 2352 + first + b"b" * 2352 + second))
    result = DirectCd(owner).subchannel(
        SectorAddress(75), SectorCount(2), CancellationToken()
    )

    assert result == first + second
    assert owner.calls == [
        (bytes.fromhex("BE 00 00 00 00 4B 00 00 02 F8 01 00"), 4896, 30000)
    ]


@pytest.mark.parametrize("size", [0, 1, 2351])
def test_settled_short_audio_is_retryable_read_failure(size: int) -> None:
    owner = ScriptedOwner(success(bytes(size)))
    reader = DirectCd(owner)
    with pytest.raises(DeviceError) as caught:
        reader.audio(SectorAddress(0), SectorCount(1), CancellationToken())

    assert caught.value.code == DeviceErrorCode.READ_FAILED
    assert reader.media_unchanged
    assert len(owner.calls) == 1


@pytest.mark.parametrize(
    ("transferred", "data"),
    [(2353, bytes(2352)), (2351, bytes(2352)), (-1, b"")],
)
def test_native_realized_count_must_fit_the_receive_buffer(
    transferred: int, data: bytes
) -> None:
    owner = ScriptedOwner((0, 2, 0, transferred, b"", data))
    with pytest.raises(DeviceError) as caught:
        DirectCd(owner).audio(SectorAddress(0), SectorCount(1), CancellationToken())
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize(
    ("service", "status", "sense", "expected"),
    [
        (1, 1, b"", DeviceErrorCode.TIMEOUT),
        (1, 2, fixed_sense(5), DeviceErrorCode.TIMEOUT),
        (1, 3, b"", DeviceErrorCode.READ_FAILED),
        (1, 4, b"", DeviceErrorCode.MEDIA_CHANGED),
        (1, 5, b"", DeviceErrorCode.MEDIA_CHANGED),
        (2, 2, fixed_sense(6, 0x29), DeviceErrorCode.MEDIA_CHANGED),
        (2, 2, fixed_sense(2, 0x3A), DeviceErrorCode.MEDIA_CHANGED),
        (2, 2, b"\x72\x06\x28\x00", DeviceErrorCode.MEDIA_CHANGED),
        (2, 2, b"\x73\x05\x24\x00", DeviceErrorCode.UNSUPPORTED),
        (2, 2, fixed_sense(5, 0x20), DeviceErrorCode.UNSUPPORTED),
        (2, 2, fixed_sense(3, 0x11), DeviceErrorCode.READ_FAILED),
        (2, 2, b"\x70\0\x05", DeviceErrorCode.READ_FAILED),
        (2, 8, b"", DeviceErrorCode.BUSY),
        (2, 0x18, b"", DeviceErrorCode.BUSY),
        (2, 0x28, b"", DeviceErrorCode.BUSY),
        (0, 0, b"", DeviceErrorCode.INVALID_RESPONSE),
        (5, 0, b"", DeviceErrorCode.READ_FAILED),
    ],
)
def test_service_and_task_status_are_decoded_together(
    service: int,
    status: int,
    sense: bytes,
    expected: DeviceErrorCode,
) -> None:
    owner = ScriptedOwner((0, service, status, 2352, sense, bytes(2352)))
    reader = DirectCd(owner)
    with pytest.raises(DeviceError) as caught:
        reader.audio(SectorAddress(0), SectorCount(1), CancellationToken())

    assert caught.value.code == expected
    assert reader.media_unchanged == (expected != DeviceErrorCode.MEDIA_CHANGED)
    assert len(owner.calls) == 1
    assert owner.calls[0][2] == 30000
    if expected == DeviceErrorCode.MEDIA_CHANGED:
        with pytest.raises(DeviceError) as again:
            reader.audio(SectorAddress(0), SectorCount(1), CancellationToken())
        assert again.value.code == DeviceErrorCode.MEDIA_CHANGED
        assert len(owner.calls) == 1


@pytest.mark.parametrize(
    "sense",
    [
        bytes.fromhex("F0 00 03 00 00 00 00 0A 00 00 00 00 11 07 00 00 00 00"),
        bytes.fromhex("71 00 03 00 00 00 00 0A 00 00 00 00 11 07 00 00 00 00"),
        bytes.fromhex("72 03 11 07"),
        bytes.fromhex("73 03 11 07"),
    ],
)
def test_check_condition_retains_exact_sense_diagnostics(sense: bytes) -> None:
    owner = ScriptedOwner((0, 2, 2, 0, sense, b""))
    with pytest.raises(DeviceError) as caught:
        DirectCd(owner).audio(SectorAddress(0), SectorCount(1), CancellationToken())

    assert caught.value.code == DeviceErrorCode.READ_FAILED
    assert str(caught.value) == (
        "Optical command failed: service 2, status 0x02, "
        "sense key 0x03, ASC 0x11, ASCQ 0x07"
    )


@pytest.mark.parametrize("sense", [b"", b"\x70\0\x03", b"\xff" * 100])
def test_unrecognized_sense_diagnostic_is_bounded(sense: bytes) -> None:
    owner = ScriptedOwner((0, 2, 2, 0, sense, b""))
    with pytest.raises(DeviceError) as caught:
        DirectCd(owner).audio(SectorAddress(0), SectorCount(1), CancellationToken())

    expected = sense[:32].hex(" ").upper() or "none"
    if len(sense) > 32:
        expected += " ..."
    assert str(caught.value).endswith(f"unrecognized sense: {expected}")
    assert caught.value.code == DeviceErrorCode.READ_FAILED


def test_media_change_keeps_the_sense_reason_after_invalidating_the_owner() -> None:
    owner = ScriptedOwner((0, 2, 2, 0, bytes.fromhex("72 06 29 03"), b""))
    reader = DirectCd(owner)
    with pytest.raises(DeviceError) as caught:
        reader.audio(SectorAddress(0), SectorCount(1), CancellationToken())

    assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert str(caught.value).endswith("sense key 0x06, ASC 0x29, ASCQ 0x03")
    assert not reader.media_unchanged


@pytest.mark.parametrize(
    ("native_code", "expected"),
    [
        (0xE00002C0, DeviceErrorCode.DISCONNECTED),
        (0xE00002C1, DeviceErrorCode.PERMISSION_DENIED),
        (0xE00002C5, DeviceErrorCode.BUSY),
        (0xE00002C7, DeviceErrorCode.UNSUPPORTED),
        (0xE00002CD, DeviceErrorCode.CLOSED),
        (0xE00002D6, DeviceErrorCode.TIMEOUT),
        (0xE00002E4, DeviceErrorCode.MEDIA_CHANGED),
        (0xE00002E8, DeviceErrorCode.INVALID_RESPONSE),
        (0xE00002CA, DeviceErrorCode.READ_FAILED),
    ],
)
def test_native_exception_mapping(native_code: int, expected: DeviceErrorCode) -> None:
    assert optical_error(NativeError(native_code)).code == expected
    assert optical_error(NativeError(native_code - 2**32)).code == expected


@pytest.mark.parametrize("exception", [False, True])
def test_acquired_device_disappearance_invalidates_the_insertion(
    exception: bool,
) -> None:
    reply = NativeError(0xE00002C0) if exception else (0xE00002C0, 0, 0, 0, b"", b"")
    owner = ScriptedOwner(reply)
    reader = DirectCd(owner)
    with pytest.raises(DeviceError) as caught:
        reader.audio(SectorAddress(0), SectorCount(1), CancellationToken())
    assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert not reader.media_unchanged


def test_native_media_change_discards_successful_payload() -> None:
    owner = ScriptedOwner(success(bytes(2352)))
    owner.after_command = lambda: setattr(owner, "media_unchanged", False)
    reader = DirectCd(owner)
    with pytest.raises(DeviceError) as caught:
        reader.audio(SectorAddress(0), SectorCount(1), CancellationToken())
    assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert not reader.media_unchanged


def test_cancellation_waits_for_settled_call_and_keeps_reset_invalidation() -> None:
    token = CancellationToken()
    owner = ScriptedOwner((0, 1, 5, 0, b"", b""))
    owner.after_command = token.cancel
    reader = DirectCd(owner)
    with pytest.raises(JobCancelled):
        reader.audio(SectorAddress(0), SectorCount(1), token)
    assert len(owner.calls) == 1
    assert not reader.media_unchanged
    assert reader.close() is None


def test_cancellation_before_call_does_not_issue_a_command() -> None:
    owner = ScriptedOwner()
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        DirectCd(owner).audio(SectorAddress(0), SectorCount(1), token)
    assert not owner.calls


def test_close_forwards_cleanup_once_and_rejects_later_commands() -> None:
    owner = ScriptedOwner()
    owner.cleanup_error = "Could not remount the volume"
    reader = DirectCd(owner)
    assert reader.owner is owner
    assert reader.close() == reader.close() == 1234
    assert owner.close_calls == 1
    assert reader.cleanup_error == owner.cleanup_error
    with pytest.raises(DeviceError) as caught:
        reader.audio(SectorAddress(0), SectorCount(1), CancellationToken())
    assert caught.value.code == DeviceErrorCode.CLOSED


def test_full_toc_trims_transport_padding_and_validates_the_layout() -> None:
    toc = full_toc()
    owner = ScriptedOwner(success(toc + bytes(16)))
    assert DirectCd(owner).toc(CancellationToken()) == toc
    assert owner.calls == [
        (bytes.fromhex("43 02 02 00 00 00 00 10 00 00"), 4096, 10000)
    ]

    malformed = bytearray(toc)
    malformed[7] = 0x99
    with pytest.raises(DeviceError) as caught:
        DirectCd(ScriptedOwner(success(bytes(malformed)))).toc(CancellationToken())
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_cd_text_uses_bounded_header_then_declared_complete_reply() -> None:
    text = b"\x00\x14\0\0" + bytes(18)
    owner = ScriptedOwner(success(text[:4]), success(text))
    assert DirectCd(owner).cd_text(CancellationToken()) == text
    assert [call[1] for call in owner.calls] == [4, 22]
    assert all(call[0][:3] == b"\x43\0\x05" for call in owner.calls)
    assert all(timeout == 10000 for _, _, timeout in owner.calls)

    owner = ScriptedOwner(success(text[:4]), success(text[:-1]))
    with pytest.raises(DeviceError) as caught:
        DirectCd(owner).cd_text(CancellationToken())
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_empty_metadata_is_distinct_from_command_failure() -> None:
    empty_text = b"\0\x02\0\0"
    absent_catalog = b"\0\x14\0\x14\x02" + bytes(19)
    owner = ScriptedOwner(success(empty_text), success(absent_catalog))
    reader = DirectCd(owner)
    assert reader.cd_text(CancellationToken()) == empty_text
    assert reader.catalog(CancellationToken()) is None

    owner = ScriptedOwner((0, 2, 2, 0, fixed_sense(3), b""))
    with pytest.raises(DeviceError) as caught:
        DirectCd(owner).catalog(CancellationToken())
    assert caught.value.code == DeviceErrorCode.READ_FAILED


def test_identifiers_keep_validity_and_track_validation() -> None:
    catalog = bytearray(24)
    catalog[1], catalog[3], catalog[4], catalog[8] = 0x14, 20, 2, 0x80
    catalog[9:22] = b"1234567890123"
    isrc = bytearray(24)
    isrc[1], isrc[3], isrc[4], isrc[6], isrc[8] = 0x14, 20, 3, 7, 0x80
    isrc[9:21] = b"USABC2600001"
    owner = ScriptedOwner(success(bytes(catalog)), success(bytes(isrc)))
    reader = DirectCd(owner)

    assert reader.catalog(CancellationToken()) == "1234567890123"
    assert reader.isrc(7, CancellationToken()) == "USABC2600001"
    assert owner.calls[0][0] == bytes.fromhex("42 00 40 02 00 00 00 00 18 00")
    assert owner.calls[1][0] == bytes.fromhex("42 00 40 03 00 00 07 00 18 00")
    assert all(timeout == 10000 for _, _, timeout in owner.calls)

    owner = ScriptedOwner(success(bytes(isrc)))
    with pytest.raises(DeviceError) as caught:
        DirectCd(owner).isrc(8, CancellationToken())
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_speed_uses_shared_mmc_decoder_and_automatic_command() -> None:
    capabilities = bytearray(24)
    capabilities[1], capabilities[8], capabilities[9] = 22, 0x2A, 14
    capabilities[16:18] = (4224).to_bytes(2, "big")
    capabilities[22:24] = (2112).to_bytes(2, "big")
    owner = ScriptedOwner(
        success(bytes(capabilities[:8])),
        success(bytes(capabilities)),
        success(b""),
        success(b""),
    )
    reader = DirectCd(owner)
    speed = reader.read_speed(CancellationToken())
    assert speed.current_kbps == 2112
    assert speed.maximum_kbps == 4224
    reader.set_read_speed(None, CancellationToken())
    reader.set_read_speed(704, CancellationToken())

    assert owner.calls[2] == (
        bytes.fromhex("BB 00 FF FF FF FF 00 00 00 00 00 00"),
        0,
        10000,
    )
    assert owner.calls[3][0][2:6] == bytes.fromhex("02 C0 FF FF")
    assert all(timeout == 10000 for _, _, timeout in owner.calls)
