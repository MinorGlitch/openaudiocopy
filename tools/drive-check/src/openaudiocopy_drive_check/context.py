"""What the tests share: the chosen drive, its loaded disc and Drive Check's settings.

The bench keeps its own state. It never reads or writes OpenAudioCopy's saved
drive settings, offsets or library, so a run on a real drive leaves the
application's configuration as it was.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.application.media import check_disc
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceErrorCode
from openaudiocopy.core.writing.devices import Recorder
from openaudiocopy.demo.workspace import DemoWorkspace
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.detection.model import DriveDetection
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.devices.offsets.model import DriveOffset
from openaudiocopy.devices.writing.native import NativeWriter
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import (
    HttpTransport,
    HttpxTransport,
    Request,
    Response,
    TransportError,
)
from openaudiocopy.external.resources import FetchMode, ResourceClient

from .model import NotSupported, Skipped


class OfflineTransport:
    """Refuses every request, so lookups answer only from Drive Check's own cache."""

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        raise TransportError("Online lookups are turned off in Drive Check")


@dataclass(frozen=True, slots=True)
class DriveChoice:
    """One entry of the drive picker."""

    identifier: str
    name: str
    media_present: bool
    unavailable_reason: str = ""
    virtual: bool = False


class CheckContext:
    def __init__(
        self,
        hardware: HardwareService,
        identifier: str,
        scratch: Path,
        *,
        workspace: DemoWorkspace | None = None,
        online: bool = False,
        log: Callable[[str], None] = lambda _message: None,
    ) -> None:
        self.hardware = hardware
        self.identifier = identifier
        self.scratch = scratch
        self.workspace = workspace
        self.online = online
        self.log = log
        self.drive: HardwareDrive | None = None
        self.identity: HardwareIdentity | None = None
        self.disc_problem = ""
        # Results of earlier tests on this disc, which later tests use as the
        # application would: a detected read offset and the read features.
        self.read_offset: int | None = None
        # The drive's offset record for this run. It outlives the disc, so
        # calibration can go on with the next album.
        self.offset: DriveOffset | None = None
        self.detection: DriveDetection | None = None
        if workspace is not None:
            self.drive = workspace.drive
            self.identity = workspace.drive.identity

    @property
    def virtual(self) -> bool:
        return self.workspace is not None

    def load_disc(self, cancel: CancellationToken) -> HardwareDrive | None:
        """Load the drive's audio CD, keeping the loaded one while it is unchanged.

        The drive's identity is read even without a disc. None means there is
        no audio CD; disc_problem says why.
        """
        update = check_disc(
            self.hardware,
            self.identifier,
            self.drive,
            cancel,
            known=self.identity,
        )
        if update.identity is not None:
            self.identity = update.identity

        if update.drive is None:
            self.forget_disc()
            self.disc_problem = update.message or "No audio CD in the drive"
            if update.error == DeviceErrorCode.DISCONNECTED:
                self.identity = None
            return None

        drive = update.drive
        if drive is not self.drive:
            # Another disc, or the first one: earlier results belong to the
            # previous disc. The virtual drive declares its own read features,
            # as the application's virtual workspace configures them.
            self.forget_disc()
            if self.workspace is not None:
                drive = self.workspace.prepare_drive(drive)
            self.log(f"Loaded disc: {len(drive.layout.tracks)} tracks")
        self.drive = drive
        self.disc_problem = ""
        return drive

    def require_drive(self, cancel: CancellationToken) -> HardwareDrive:
        drive = self.load_disc(cancel)
        if drive is None:
            raise Skipped(f"No audio CD loaded: {self.disc_problem}")
        return drive

    def configured_drive(self, cancel: CancellationToken) -> HardwareDrive:
        """The drive with the read features Detect Read Features found here."""
        drive = self.require_drive(cancel)
        if drive.secure_settings is None:
            raise Skipped("Run Detect Read Features first")
        return drive

    def require_identity(self) -> HardwareIdentity:
        if self.identity is None:
            raise NotSupported("The drive did not report its model and firmware")
        return self.identity

    def use_drive(self, drive: HardwareDrive) -> None:
        """Keep a drive configured from a test's results for the tests after it."""
        self.drive = drive

    def forget_disc(self) -> None:
        self.drive = None
        self.read_offset = None
        self.detection = None

    def offset_record(self) -> DriveOffset:
        """Drive Check's own offset record, kept for this run: unconfigured until
        a published lookup or a measurement sets it."""
        identity = self.require_identity()
        if self.offset is None or self.offset.identity != identity:
            self.offset = DriveOffset(identity=identity)
        return self.offset

    def require_online(self) -> None:
        if not self.online:
            raise Skipped("Online lookups are off; tick Allow online lookups")

    @property
    def fetch_mode(self) -> FetchMode:
        return FetchMode.ONLINE if self.online else FetchMode.OFFLINE

    def resources(self) -> ResourceClient:
        """Web lookups: the virtual workspace's closed services, or the internet.

        Real lookups are cached in Drive Check's scratch folder only. With online
        lookups off, the transport refuses every request.
        """
        if self.workspace is not None:
            return self.workspace.resources

        transport: HttpTransport = OfflineTransport()
        if self.online:
            transport = HttpxTransport()
        cache = ResponseCache(self.scratch / "cache" / "responses.sqlite3")
        return ResourceClient(transport, cache)

    def writing(self) -> WritingService:
        """The application's writing service, for the chosen drive."""
        root = self.scratch / "writing"
        if self.workspace is not None:
            writer = self.workspace.writer
            return WritingService(
                writer,
                root,
                writer.load,
                writer.reserve,
                finish_disc=writer.finish,
            )

        return WritingService(
            NativeWriter(),
            root,
            self.hardware.load,
            self.hardware.reserve,
            self.hardware.reserve_all,
        )

    def recorder(self, service: WritingService, cancel: CancellationToken) -> Recorder:
        """The recorder that is the chosen drive."""
        recorders = service.discover(cancel)
        if self.workspace is not None:
            # The virtual drive and the virtual recorder are one burner.
            return self.workspace.writer.recorder
        for recorder in recorders:
            if recorder.identifier == self.identifier:
                return recorder
        listed = ", ".join(recorder.name for recorder in recorders) or "none"
        raise NotSupported(
            f"The chosen drive is not among the recorders found ({listed})"
        )
