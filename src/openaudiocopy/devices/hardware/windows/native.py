"""CD-ROM class-driver reads with explicit device and media lifetime checks."""

import mmap
import struct
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.subchannel import QPosition
from openaudiocopy.core.models.drive_speed import DriveSpeed, validate_rate
from openaudiocopy.core.models.read_command import DEFAULT_METHOD, ReadMethod
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorAddress, SectorCount

from ..audio import validate_audio_size
from ..capabilities import HardwareIdentity, native_identity
from ..mmc_audio import (
    EdgeAddressing,
    EdgeForms,
    pointers_from_block_error_data,
    read_cd_audio,
    read_cd_subchannel,
    validate_sector_range,
)
from ..mmc_metadata import (
    IDENTIFIER_BYTES,
    MAX_CD_TEXT_BYTES,
    decode_identifier,
    read_cd_text,
    validate_track,
)
from ..mmc_position import position_samples
from ..mmc_speed import read_speed
from ..read_commands import BlockMode, enter_audio_blocks, restore_blocks
from ..toc import MAX_TOC_BYTES, declared_toc
from .abi import (
    CD_RAW_SECTOR_WITH_C2_SIZE,
    CD_RAW_SECTOR_WITH_SUBCODE_SIZE,
    CDDA,
    CHECK_VERIFY,
    QUERY_PROPERTY,
    RAW_READ,
    RAW_WITH_C2,
    RAW_WITH_SUBCODE,
    READ_Q_CHANNEL,
    READ_TOC_EX,
    RawReadInfo,
)
from .discovery import WindowsDevice, discover_devices
from .kernel import CommandKernelCalls, KernelApi, KernelCalls
from .presence import DevicePresence
from .scsi import ScsiTransport


def _check_program_range(start: SectorAddress, count: SectorCount) -> None:
    """Ordinary audio reads start at sector zero or later."""
    if not 0 <= start <= 0xFFFFFFFF or not 1 <= count <= 64 or start + count > 2**32:
        raise DeviceError(
            DeviceErrorCode.OUT_OF_RANGE, "Invalid native CD sector range"
        )


class NativeCd:
    def __init__(
        self,
        device: WindowsDevice,
        handle: int,
        api: KernelCalls,
        discover: Callable[
            [CancellationToken], tuple[WindowsDevice, ...]
        ] = discover_devices,
        *,
        presence: DevicePresence | None = None,
    ) -> None:
        self._device = device
        self._handle = handle
        self._api = api
        self._discover = discover
        self._presence = presence
        self._closed = False
        self._max_transfer_bytes: int | None = None
        self._transfer_alignment = 1
        self._alignment = mmap.PAGESIZE
        self._command_handle: int | None = None
        self._tray_locked = False
        self._read_method = DEFAULT_METHOD
        self._edges = EdgeAddressing()
        # The block mode to put back when Density is no longer in use.
        self._former_blocks: BlockMode | None = None

    @property
    def read_method(self) -> ReadMethod:
        return self._read_method

    def edge_forms(self) -> EdgeForms:
        """The READ CD form the drive last answered at each edge."""
        return self._edges.answered

    def use_read_method(self, method: ReadMethod, cancel: CancellationToken) -> None:
        """Read audio with this method from now on.

        The class driver's raw read sends only the default READ CD, so every
        other method goes through the SCSI pass-through handle.
        """
        if method == self._read_method:
            return
        self._leave_audio_blocks(cancel)
        self._read_method = method
        self._edges = EdgeAddressing()

    def set_tray(self, opened: bool, cancel: CancellationToken) -> None:
        self._control(0x2D4808 if opened else 0x2D480C, b"", 0, cancel)

    def set_tray_locked(self, locked: bool, cancel: CancellationToken) -> None:
        cancel.check()
        if locked == self._tray_locked:
            return
        if locked:
            self._tray_locked = True
        try:
            # EJECTION_CONTROL counts locks per handle and releases them if
            # the process exits. MEDIA_REMOVAL has no such caller ownership.
            self._control(0x2D0940, bytes((locked,)), 0, cancel)
        except DeviceError as error:
            if locked and error.code == DeviceErrorCode.UNSUPPORTED:
                self._tray_locked = False
            raise
        self._tray_locked = locked

    @classmethod
    def open(cls, device: WindowsDevice) -> NativeCd:
        api = KernelApi()
        presence = DevicePresence()
        return cls(device, api.open(device.path), api, presence=presence)

    def _control(
        self,
        command: int,
        payload: bytes,
        capacity: int,
        cancel: CancellationToken,
        *,
        alignment: int = 1,
    ) -> bytes:
        cancel.check()
        if self._closed:
            raise DeviceError(
                DeviceErrorCode.CLOSED, "Windows optical handle is closed"
            )

        result = self._api.control(
            self._handle, command, payload, capacity, alignment=alignment
        )
        cancel.check()
        if len(result) > capacity:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Device exceeded the receive buffer"
            )
        return result

    def generation(self, cancel: CancellationToken) -> str:
        cancel.check()
        if self._presence is not None:
            self._presence.check(self._device, cancel)
            arrival = self._device.arrival
        else:
            arrival = self._discovered_arrival(cancel)

        response = self._control(CHECK_VERIFY, b"", 4, cancel)
        if len(response) != 4:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Windows did not return a media-change count",
            )
        return f"{arrival}:{int.from_bytes(response, 'little')}"

    def _discovered_arrival(self, cancel: CancellationToken) -> int:
        current = next(
            (
                item
                for item in self._discover(cancel)
                if item.identifier == self._device.identifier
            ),
            None,
        )
        if current is None:
            raise DeviceError(
                DeviceErrorCode.DISCONNECTED, "The optical drive was disconnected"
            )
        if current.arrival is None or self._device.arrival is None:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Windows did not provide the optical drive's arrival identity",
            )
        if (
            current.arrival != self._device.arrival
            or current.path.casefold() != self._device.path.casefold()
        ):
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "The optical drive was reconnected"
            )

        return current.arrival

    def toc(self, cancel: CancellationToken) -> bytes:
        # CDROM_READ_TOC_EX: Format=2, Msf=1, session/track and reserved bytes zero.
        return declared_toc(
            self._control(READ_TOC_EX, b"\x82\0\0\0", MAX_TOC_BYTES, cancel)
        )

    def cd_text(self, cancel: CancellationToken) -> bytes:
        self._load_transfer_limits(cancel)
        assert self._max_transfer_bytes is not None
        maximum = min(self._max_transfer_bytes, MAX_CD_TEXT_BYTES)

        def read(size: int, token: CancellationToken) -> bytes:
            # READ_TOC_EX validates the allocation length against the adapter
            # mask, independently of the receive buffer's address alignment.
            capacity = (size + self._transfer_alignment - 1) & -self._transfer_alignment
            if capacity > maximum:
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED,
                    "Aligned CD-Text response exceeds the transfer limit",
                )
            data = self._control(
                READ_TOC_EX,
                b"\x05\0\0\0",
                capacity,
                token,
                alignment=self._alignment,
            )
            if len(data) < size:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "Windows returned an incomplete CD-Text transfer",
                )
            return data[:size]

        def command(cdb: bytes, size: int, token: CancellationToken) -> bytes:
            # Opened only after the class driver refused the request, to ask
            # whether the drive reads CD-Text and the disc simply has none.
            return self._command_transport(token).command(cdb, size, token)

        return read_cd_text(read, cancel, command=command)

    def catalog(self, cancel: CancellationToken) -> str | None:
        data = self._control(READ_Q_CHANNEL, b"\x02\0", IDENTIFIER_BYTES, cancel)
        return decode_identifier(data)

    def isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        validate_track(track_number)
        data = self._control(
            READ_Q_CHANNEL, bytes((3, track_number)), IDENTIFIER_BYTES, cancel
        )
        return decode_identifier(data, track=track_number)

    def _property_descriptor(
        self, property_id: int, minimum: int, cancel: CancellationToken
    ) -> bytes:
        query = property_id.to_bytes(4, "little") + bytes(8)
        header = self._control(QUERY_PROPERTY, query, 8, cancel)
        if len(header) != 8:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Missing storage descriptor header"
            )
        size = int.from_bytes(header[4:8], "little")
        if not minimum <= size <= 65536:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid storage descriptor size"
            )
        descriptor = self._control(QUERY_PROPERTY, query, size, cancel)
        if len(descriptor) != size or descriptor[:8] != header:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Incomplete storage descriptor"
            )
        return descriptor

    def identity(self, cancel: CancellationToken) -> HardwareIdentity | None:
        try:
            descriptor = self._property_descriptor(0, 36, cancel)
        except DeviceError as error:
            if error.code == DeviceErrorCode.UNSUPPORTED:
                return None
            raise
        if descriptor[8] != 5:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Storage identity is not an optical device",
            )

        values = []
        for field in (12, 16, 20):
            offset = int.from_bytes(descriptor[field : field + 4], "little")
            if not offset:
                values.append("")
                continue
            if not 36 <= offset < len(descriptor):
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "Invalid storage identity string offset",
                )
            end = descriptor.find(b"\0", offset)
            if end < 0:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "Unterminated storage identity string",
                )
            try:
                values.append(descriptor[offset:end].decode("ascii").strip())
            except UnicodeError as error:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE, "Invalid storage identity string"
                ) from error
        # Some USB enclosures report the model in the vendor field and leave the
        # product blank. The identity needs only the firmware, as on Linux and macOS.
        vendor, product, firmware = values
        bus = int.from_bytes(descriptor[28:32], "little")
        return native_identity(
            model=f"{vendor} {product}".strip(),
            firmware=firmware,
            transport="windows-cdrom-raw-v1",
            connection=f"bus-{bus}",
        )

    def _load_transfer_limits(self, cancel: CancellationToken) -> None:
        if self._max_transfer_bytes is not None:
            return

        descriptor = self._property_descriptor(1, 24, cancel)

        maximum = int.from_bytes(descriptor[8:12], "little")
        pages = int.from_bytes(descriptor[12:16], "little")
        alignment = int.from_bytes(descriptor[16:20], "little") + 1
        if not 0 < alignment <= 1024 * 1024 or alignment & (alignment - 1):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid adapter alignment mask"
            )
        # Page-aligned receive buffers make the physical-page limit independent
        # of the Python allocator's starting offset within a page.
        maximum = min(maximum, pages * mmap.PAGESIZE)
        self._transfer_alignment = alignment
        self._alignment = max(alignment, mmap.PAGESIZE)
        self._max_transfer_bytes = maximum

    def _transfer_limit(self, cancel: CancellationToken, stride: int) -> int:
        self._load_transfer_limits(cancel)
        assert self._max_transfer_bytes is not None
        sectors = min(64, self._max_transfer_bytes // stride)
        if sectors < 1:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Adapter transfer limit is smaller than one raw sector",
            )
        return sectors

    def _read_raw(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        mode: int,
        stride: int,
    ) -> bytes:
        cancel.check()
        _check_program_range(start, count)

        limit = self._transfer_limit(cancel, stride)
        if limit < 1:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Transfer limit cannot fit a raw sector"
            )
        chunks = []
        consumed = 0
        while consumed < count:
            amount = min(limit, count - consumed)
            # RAW_READ always addresses cooked 2048-byte sectors, independently
            # of the returned main-channel, C2 and subchannel byte count.
            request = RawReadInfo((start + consumed) * 2048, amount, mode)
            capacity = amount * stride
            data = self._control(
                RAW_READ, bytes(request), capacity, cancel, alignment=self._alignment
            )
            if mode in (CDDA, RAW_WITH_C2):
                validate_audio_size(data, capacity)
            elif len(data) != capacity:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "Windows returned an incomplete raw transfer",
                )
            chunks.append(data)
            consumed += amount
        return b"".join(chunks)

    def audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        c2: bool = False,
    ) -> bytes:
        if self._read_method != DEFAULT_METHOD:
            _check_program_range(start, count)
            return self._command_audio(start, count, cancel, c2=c2, edges=None)

        stride = CD_RAW_SECTOR_WITH_C2_SIZE if c2 else SECTOR_BYTES
        data = self._read_raw(
            start,
            count,
            cancel,
            mode=RAW_WITH_C2 if c2 else CDDA,
            stride=stride,
        )
        if not c2:
            return data

        # RawWithC2 makes the class driver ask for C2 and block-error data.
        return pointers_from_block_error_data(data)

    def subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        """Read addressed raw P-W symbols, preserving their interleaved bits."""
        validate_sector_range(start, count)
        if start < 0:
            transport = self._command_transport(cancel)
            return read_cd_subchannel(
                transport.command, start, count, transport.maximum_bytes, cancel
            )

        # RawWithSubCode uses READ CD with any sector type and raw P-W selection
        # in Microsoft's cdrom sample (win11-22h2, ioctl.c:7317). The driver
        # returns 2352 main-channel bytes followed by 96 subchannel bytes.
        stride = CD_RAW_SECTOR_WITH_SUBCODE_SIZE
        data = self._read_raw(
            start,
            count,
            cancel,
            mode=RAW_WITH_SUBCODE,
            stride=stride,
        )
        return b"".join(
            data[offset + SECTOR_BYTES : offset + stride]
            for offset in range(0, len(data), stride)
        )

    def position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        transport = self._command_transport(cancel)
        return position_samples(transport.command, start, end, cancel, play=play)

    def _command_transport(self, cancel: CancellationToken) -> ScsiTransport:
        cancel.check()
        if self._closed:
            raise DeviceError(
                DeviceErrorCode.CLOSED, "Windows optical handle is closed"
            )
        if not isinstance(self._api, CommandKernelCalls):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "MMC command access is unavailable"
            )
        self._load_transfer_limits(cancel)
        assert self._max_transfer_bytes is not None
        if self._max_transfer_bytes < 16:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Adapter transfer limit is too small"
            )
        if self._command_handle is None:
            self._command_handle = self._api.open_commands(self._device.path)
            cancel.check()
        return ScsiTransport(
            self._api,
            self._command_handle,
            self._alignment,
            maximum_bytes=min(self._max_transfer_bytes, 16 * 1024),
        )

    def edge_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        c2: bool = False,
    ) -> bytes:
        return self._command_audio(start, count, cancel, c2=c2, edges=self._edges)

    def _command_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        c2: bool,
        edges: EdgeAddressing | None,
    ) -> bytes:
        """Read audio with the chosen method through the pass-through handle."""
        transport = self._command_transport(cancel)
        if self._read_method.density and self._former_blocks is None:
            self._former_blocks = enter_audio_blocks(
                transport.command, transport.send, self._read_method, cancel
            )

        return read_cd_audio(
            transport.command,
            start,
            count,
            transport.maximum_bytes,
            cancel,
            c2=c2,
            method=self._read_method,
            edges=edges,
        )

    def _leave_audio_blocks(self, cancel: CancellationToken) -> None:
        former, self._former_blocks = self._former_blocks, None
        if former is not None:
            restore_blocks(self._command_transport(cancel).send, former, cancel)

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        transport = self._command_transport(cancel)
        return read_speed(
            transport.command, cancel, maximum_bytes=transport.maximum_bytes
        )

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        if kbps is not None:
            validate_rate(kbps)
        # CDROM_SET_SPEED: request type, read/write kB/s, default rotation.
        request = struct.pack("<IHHI", 0, 0xFFFF if kbps is None else kbps, 0xFFFF, 0)
        self._control(0x24060, request, 0, cancel)

    def close(self) -> None:
        if not self._closed:
            try:
                try:
                    self._leave_audio_blocks(CancellationToken())
                finally:
                    self.set_tray_locked(False, CancellationToken())
            finally:
                self._closed = True
                try:
                    if self._command_handle is not None:
                        self._api.close(self._command_handle)
                finally:
                    self._api.close(self._handle)
