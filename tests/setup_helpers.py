"""Offline setup services using the production virtual workspace."""

from openaudiocopy.application.setup import SetupService
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.names import DriveNames
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.preferences import Preferences


def make_setup(settings: Preferences) -> SetupService:
    assert settings.path is not None
    workspace = open_workspace(
        settings.path.parent / "virtual", ALBUMS[1], Scenario.CLEAN
    )
    workspace.backend.fast = True
    return SetupService(
        settings,
        workspace.hardware,
        workspace.capabilities,
        workspace.offsets,
        AccurateRipProvider(workspace.resources),
        DriveNames(workspace.library_path.parent / "drive-names.cfg"),
        prepare_drive=workspace.prepare_drive,
    )
