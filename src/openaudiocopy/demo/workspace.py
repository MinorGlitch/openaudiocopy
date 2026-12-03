"""Compose an isolated library, simulated drive and ordinary service adapters."""

import os
from dataclasses import dataclass, replace
from pathlib import Path

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.cover_art import CoverArtProvider
from openaudiocopy.external.musicbrainz.provider import MusicBrainzProvider
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.repository import Library

from .backend import DemoBackend
from .catalog import Album, Scenario
from .library import seed_library
from .services import resources
from .writing import VirtualWriter

DEMO_CONTACT = "virtual-workspace.invalid"


@dataclass(frozen=True)
class DemoWorkspace:
    album: Album
    scenario: Scenario
    drive: HardwareDrive
    resources: ResourceClient
    library_path: Path
    capabilities: CapabilityStore
    offsets: OffsetStore
    # The album's metadata; None for a test CD, which has none.
    saved_record: DiscRecord | None
    hardware: HardwareService
    backend: DemoBackend
    writer: VirtualWriter

    def prepare_drive(self, drive: HardwareDrive) -> HardwareDrive:
        return configure_virtual(drive, self.backend, self.capabilities)

    @property
    def record(self) -> DiscRecord:
        """The album's saved metadata."""
        if self.saved_record is None:
            raise ValueError("A test CD has no metadata")
        return self.saved_record

    def load_record(self) -> DiscRecord | None:
        records = Library(self.library_path).find_by_toc(self.drive.layout.toc_hash)
        return records[0] if len(records) == 1 else None


def configure_virtual(
    drive: HardwareDrive, backend: DemoBackend, capabilities: CapabilityStore
) -> HardwareDrive:
    drive = drive.with_declared_features(backend.read_features)
    if backend.album.mixed:
        authored = {track.number: track for track in backend.album.layout.tracks}
        drive = drive.with_layout(
            replace(
                drive.layout,
                tracks=tuple(
                    authored[track.number] if track.kind == TrackKind.DATA else track
                    for track in drive.layout.tracks
                ),
            )
        )
    saved = capabilities.load(drive.identity)
    return configure(drive, saved) if saved is not None else drive


def open_workspace(root: Path, album: Album, scenario: Scenario) -> DemoWorkspace:
    token = CancellationToken()
    backend = DemoBackend(
        album,
        scenario,
        fast=os.environ.get("OPENAUDIOCOPY_VIRTUAL_FAST") == "1",
    )
    hardware = HardwareService(backend)
    drive = hardware.load(backend.info.identifier, token)
    capabilities = CapabilityStore(root / "drive-capabilities")
    drive = configure_virtual(drive, backend, capabilities)
    client = resources(
        album,
        scenario,
        ResponseCache(root / "cache" / scenario.name.lower() / "responses.sqlite3"),
    )
    library_path = root / "library.sqlite3"
    records = Library(library_path).find_by_toc(drive.layout.toc_hash)
    record: DiscRecord | None = None
    if records:
        record = records[0]
    elif album.offset_test_shift is None:
        provider = MusicBrainzProvider(client, DEMO_CONTACT)
        candidate = provider.lookup(
            drive.layout, token, mode=FetchMode.OFFLINE
        ).candidates[0]
        artwork = CoverArtProvider(client)
        choices = artwork.choices(candidate.release_id, token, mode=FetchMode.OFFLINE)
        cover = artwork.fetch(choices[0], token, mode=FetchMode.OFFLINE)
        record = MetadataService(library_path, None).save(
            replace(candidate.record, artwork=(cover,)),
            token,
        )
    offsets = OffsetStore(root / "drive-offsets")
    if scenario == Scenario.LIBRARY:
        seed_library(library_path, client)
    if scenario.read_correction and offsets.load(drive.identity) is None:
        # Authored virtual hardware, isolated from real-drive settings. Service
        # fixtures continue to describe the unshifted, undamaged album.
        offsets.save(
            DriveOffset(
                identity=backend.hardware_identity,
                frames=scenario.read_correction,
                origin=OffsetOrigin.MANUAL,
            )
        )
    return DemoWorkspace(
        album=album,
        scenario=scenario,
        drive=drive,
        resources=client,
        library_path=library_path,
        capabilities=capabilities,
        offsets=offsets,
        saved_record=record,
        hardware=hardware,
        backend=backend,
        writer=VirtualWriter(root / "writing"),
    )
