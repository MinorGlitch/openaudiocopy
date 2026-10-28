"""An optical-drive simulator behind the production hardware session boundary."""

from collections import OrderedDict
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.subchannel import QPosition, decode_position
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.contracts import (
    AudioTransfer,
    DeviceListing,
    MediaSnapshot,
)

from .audio import AlbumPcm
from .catalog import Album, Scenario
from .disc_format import full_toc, subchannel
from .disc_metadata import cd_text, identifier


class DemoBackend:
    def __init__(
        self,
        album: Album,
        scenario: Scenario = Scenario.CLEAN,
        *,
        fast: bool = False,
    ) -> None:
        self.album = album
        self.layout = album.layout
        self.scenario = scenario
        self.fast = fast
        cached = scenario == Scenario.CACHED
        self.info = DriveInfo(
            identifier=f"virtual:openaudiocopy:{'cached' if cached else 'direct'}",
            name=f"Virtual CD drive · {album.title}",
            virtual=True,
            max_read_sectors=SectorCount(64),
            supports_c2=True,
            supports_cache_bypass=True,
            supports_fresh_reads=True,
            requires_cache_bypass=cached,
        )
        # These are guarantees of this simulator's addressed reads, C2 payloads
        # and explicit cache bypass, not results from running drive detection.
        self.read_features = SecureSettings(
            align_reads=False,
            bypass_cache=cached,
            use_c2=True,
        )
        self.hardware_identity = HardwareIdentity(
            device_id=self.info.identifier,
            model="OpenAudioCopy Virtual CD",
            firmware="1",
            transport="simulated",
            environment="portable virtual drive",
        )
        self.source = AlbumPcm(self.layout, hidden_audio=scenario == Scenario.GAP_AUDIO)
        self.snapshot = MediaSnapshot(
            f"{album.key}:{scenario.name}:{uuid4()}", full_toc(self.layout)
        )
        self.removed = False
        self.cache: OrderedDict[int, bytes] = OrderedDict()

    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        cancel.check()
        return (DeviceListing(self.info, not self.removed),)

    def connect(self, identifier: str, cancel: CancellationToken) -> DemoConnection:
        cancel.check()
        if identifier != self.info.identifier:
            raise DeviceError(
                DeviceErrorCode.DISCONNECTED, "Virtual drive disconnected"
            )
        return DemoConnection(self)


class DemoConnection:
    def __init__(self, backend: DemoBackend) -> None:
        self.backend = backend
        self.info = backend.info
        self.closed = False
        self.attempts: dict[int, int] = {}
        self.reads = 0

    def _check(self, cancel: CancellationToken) -> None:
        cancel.check()
        if self.closed:
            raise DeviceError(DeviceErrorCode.CLOSED, "Virtual connection is closed")

    def identity(self, cancel: CancellationToken) -> HardwareIdentity:
        self._check(cancel)
        return self.backend.hardware_identity

    def media(self, cancel: CancellationToken) -> MediaSnapshot:
        self._check(cancel)
        if self.backend.removed:
            raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "Virtual disc was removed")
        return self.backend.snapshot

    def read_cd_text(self, cancel: CancellationToken) -> bytes:
        self.media(cancel)
        return cd_text(self.backend.album, self.backend.scenario)

    def read_catalog(self, cancel: CancellationToken) -> str | None:
        self.media(cancel)
        return identifier(self.backend.album, self.backend.scenario)

    def read_isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        self.media(cancel)
        return identifier(self.backend.album, self.backend.scenario, track_number)

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        self.media(cancel)
        self.reads += 1
        if self.backend.scenario == Scenario.MEDIA_CHANGE and self.reads >= 4:
            self.backend.removed = True
            self.media(cancel)
        layout = self.backend.layout
        if count <= 0 or not any(
            first <= start and start + count <= last
            for first, last in layout.audio_regions()
        ):
            raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Outside virtual audio")

        cached = self.backend.scenario == Scenario.CACHED
        hit = (
            cached
            and not bypass_cache
            and any(
                sector in self.backend.cache for sector in range(start, start + count)
            )
        )
        # Capability detection retains its timing model even in fast mode.
        if count == 1 or not self.backend.fast:
            cancel.wait(0.0001 if hit else (0.008 if count == 1 else 0.001))
        source = None
        if not cached:
            source = self.backend.source.read(
                SampleFramePosition(start * 588),
                SampleFrameCount(count * 588),
            )
        blocks = []
        for sector in range(start, start + count):
            cancel.check()
            pointers = bytes(294)
            if cached and not bypass_cache and sector in self.backend.cache:
                pcm = self.backend.cache[sector]
            else:
                prepared = None
                if source is not None:
                    offset = (sector - start) * 2352
                    prepared = source[offset : offset + 2352]
                pcm, pointers = self._sector(sector, prepared)
                if cached:
                    self.backend.cache[sector] = pcm
                    while len(self.backend.cache) > 16:
                        self.backend.cache.popitem(last=False)
            blocks.append(pcm + pointers if c2 else pcm)
        return AudioTransfer(b"".join(blocks), c2_pointers=c2, fresh=not hit)

    def _sector(self, sector: int, pcm: bytes | None = None) -> tuple[bytes, bytes]:
        if pcm is None:
            pcm = self.backend.source.read(
                SampleFramePosition(sector * 588),
                SampleFrameCount(588),
            )
        scenario = self.backend.scenario
        first = self.backend.layout.tracks[0]
        target = first.start + 90
        if scenario in (Scenario.GAP_RECOVERABLE, Scenario.GAP_UNREADABLE):
            target = first.pregap_start + 90
        if sector != target:
            return pcm, bytes(294)
        self.attempts[sector] = self.attempts.get(sector, 0) + 1
        if scenario in (Scenario.UNREADABLE, Scenario.GAP_UNREADABLE):
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable virtual sector")
        corrupt = scenario == Scenario.DAMAGED or (
            scenario in (Scenario.RECOVERABLE, Scenario.GAP_RECOVERABLE)
            and self.attempts[sector] == 1
        )
        if not corrupt:
            return pcm, bytes(294)

        data = bytearray(pcm)
        data[400] ^= 0x55
        flags = bytearray(294)
        if scenario in (Scenario.RECOVERABLE, Scenario.GAP_RECOVERABLE):
            flags[400 // 8] = 0x80 >> (400 % 8)
        return bytes(data), bytes(flags)

    def read_subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        self.media(cancel)
        result = bytearray()
        try:
            for sector in range(start, start + count):
                cancel.check()
                result.extend(subchannel(self.backend.layout, sector))
        except ValueError as error:
            raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, str(error)) from error
        return bytes(result)

    def close(self) -> None:
        self.closed = True

    def position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        self.media(cancel)
        positions = []
        for address in range(start, end if play else start + 1):
            cancel.check()
            position = decode_position(subchannel(self.backend.layout, address))
            if position is not None:
                positions.append(position)
        return tuple(positions)
