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
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.cover_art import CoverArtProvider
from openaudiocopy.external.musicbrainz.provider import MusicBrainzProvider
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.repository import Library

from .backend import DemoBackend
from .catalog import Album, Scenario
from .services import resources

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
    record: DiscRecord


def open_workspace(root: Path, album: Album, scenario: Scenario) -> DemoWorkspace:
    token = CancellationToken()
    backend = DemoBackend(
        album,
        scenario,
        fast=os.environ.get("OPENAUDIOCOPY_VIRTUAL_FAST") == "1",
    )
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_declared_features(backend.read_features)
    if album.mixed:
        # A later session has no bounded pregap search. Its authored data-track
        # indices are available explicitly; audio indices still require Q discovery.
        authored = {track.number: track for track in album.layout.tracks}
        drive = drive.with_layout(
            replace(
                drive.layout,
                tracks=tuple(
                    authored[track.number] if track.kind == TrackKind.DATA else track
                    for track in drive.layout.tracks
                ),
            )
        )
    capabilities = CapabilityStore(root / "drive-capabilities")
    saved = capabilities.load(drive.identity)
    if saved is not None:
        drive = configure(drive, saved)
    client = resources(
        album,
        scenario,
        ResponseCache(root / "cache" / scenario.name.lower() / "responses.sqlite3"),
    )
    library_path = root / "library.sqlite3"
    records = Library(library_path).find_by_toc(drive.layout.toc_hash)
    if records:
        record = records[0]
    else:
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
    return DemoWorkspace(
        album=album,
        scenario=scenario,
        drive=drive,
        resources=client,
        library_path=library_path,
        capabilities=capabilities,
        offsets=OffsetStore(root / "drive-offsets"),
        record=record,
    )
