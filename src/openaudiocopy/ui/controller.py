"""UI commands and presentation state. Engine work runs through the worker bridge."""

import random
import sqlite3
from collections.abc import Callable
from contextlib import suppress
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMessageBox,
)

from openaudiocopy.application.cue_export import (
    StandaloneCue,
    standalone_cue_sheets,
)
from openaudiocopy.application.drive_presets import (
    DriveRecords,
    drive_preset,
    preset_files,
)
from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.offsets import OffsetDetection
from openaudiocopy.application.power import PowerControl, SystemPower
from openaudiocopy.application.setup import SetupService
from openaudiocopy.application.writing.burn_reports import (
    burned_with,
    offset_test_burns,
)
from openaudiocopy.application.writing.calibration import is_offset_test_disc
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.layout.requirements import (
    assumption_notice,
    unresolved_audio_layout,
    without_undetermined_gaps,
)
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.naming import NamingMetadata
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import (
    AlbumMetadata,
    CueEncoding,
    CueMetadataSettings,
    OutputMode,
)
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.models.read_command import ReadMethod
from openaudiocopy.core.models.tags import edit_tag_fields, overlay_tags, tag_text
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.planning.audio import track_audio_ranges
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.core.planning.requirements import ExtractionLayoutRequirements
from openaudiocopy.core.writing.offset_test_disc import DISC_NAME as OFFSET_CD_NAME
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.power import VirtualPower
from openaudiocopy.demo.workspace import DemoWorkspace, open_workspace
from openaudiocopy.devices.drive_settings import DriveSettingsStore
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.detection.model import DriveRecord
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.devices.hardware.detection.strategy import (
    configure,
)
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.gap_settings import GapSettingsStore
from openaudiocopy.devices.names import DriveNames
from openaudiocopy.devices.offsets.model import DriveOffset
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.lrclib.search import LrclibSearch
from openaudiocopy.external.proxy import ProxyRoute, ProxyServer
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.repository import Library, NameSuggestions
from openaudiocopy.metadata.providers import provider_info
from openaudiocopy.preferences import (
    DrivePreset,
    Preferences,
    ProfileStore,
    SettingsSnapshot,
)
from openaudiocopy.preferences.catalog import catalog_settings
from openaudiocopy.preferences.commit import save_group
from openaudiocopy.preferences.id3 import comment_settings, id3_settings
from openaudiocopy.preferences.naming import naming_settings
from openaudiocopy.preferences.network import proxy_server
from openaudiocopy.preferences.normalization import normalization_settings
from openaudiocopy.preferences.reading import audio_reading, read_speed
from openaudiocopy.ui.availability import command_reason, mark_unimplemented
from openaudiocopy.ui.emphasis_controller import show_emphasis
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.extraction_controller import ExtractionController
from openaudiocopy.ui.help_pages import help_url, open_help
from openaudiocopy.ui.hidden_audio_controller import HiddenAudioController
from openaudiocopy.ui.insertion_controller import InsertionController
from openaudiocopy.ui.internet_links import INTERNET_LINKS
from openaudiocopy.ui.labels.window import print_disc_label
from openaudiocopy.ui.library_sync import LibrarySync
from openaudiocopy.ui.media_controller import MediaController
from openaudiocopy.ui.metadata_controller import show_metadata
from openaudiocopy.ui.metadata_records import pictures_from_disc, record_from_disc
from openaudiocopy.ui.models.tracks import Column
from openaudiocopy.ui.persistence_controller import PersistenceController
from openaudiocopy.ui.playback_controller import PlaybackController
from openaudiocopy.ui.proxy_password import ProxyPasswordPrompt
from openaudiocopy.ui.reading_settings import ReadingSettings, reading_settings
from openaudiocopy.ui.settings import ConfigurationWizard, SettingsDialog
from openaudiocopy.ui.settings.provider_options import (
    PROVIDER_OPTIONS,
    ProviderOptionsDialog,
    has_options,
)
from openaudiocopy.ui.settings.wizard import EacImports
from openaudiocopy.ui.state import (
    UNTITLED_DISC,
    UNTITLED_VIRTUAL_DISC,
    VIRTUAL_DISC_ARTIST,
    Disc,
    GapHandling,
    Track,
    clear_disc_information,
    format_frames,
    restore_disc_information,
)
from openaudiocopy.ui.storage import (
    default_preferences,
    library_directory,
    preference_directory,
)
from openaudiocopy.ui.task_runner import TaskDialog
from openaudiocopy.ui.theme import apply_preferences
from openaudiocopy.ui.workflows import (
    AccurateRipSubmissionDialog,
    CDInformation,
    CDInformationDialog,
    CompressionQueueDialog,
)
from openaudiocopy.ui.workflows.about import AboutDialog
from openaudiocopy.ui.workflows.beta_notice import SHOW_BETA_NOTICE, BetaNoticeDialog
from openaudiocopy.ui.workflows.c2_feature import C2FeatureDialog
from openaudiocopy.ui.workflows.cdplayer_ini import import_cdplayer_ini
from openaudiocopy.ui.workflows.clear_information import ClearInformationDialog
from openaudiocopy.ui.workflows.cover_image import get_new_cover, save_cover_image
from openaudiocopy.ui.workflows.ctdb_submission import CTDBSubmissionReview
from openaudiocopy.ui.workflows.cue_export import CuePreparationDialog, CueSaveDialog
from openaudiocopy.ui.workflows.drive_features import DriveFeaturesDialog
from openaudiocopy.ui.workflows.drive_offset import DriveOffsetDialog
from openaudiocopy.ui.workflows.engine_extraction import (
    EngineExtractionDialog,
)
from openaudiocopy.ui.workflows.existing_outputs import (
    NOT_STARTED,
    ExtractionNotStarted,
    ask_about_existing,
    replace_existing,
)
from openaudiocopy.ui.workflows.extended_information import (
    ExtendedInformationDialog,
    TrackChooserDialog,
)
from openaudiocopy.ui.workflows.gap_silence import GapSilenceDialog
from openaudiocopy.ui.workflows.hardware import HardwareDialog
from openaudiocopy.ui.workflows.hidden_audio import show_hidden_audio
from openaudiocopy.ui.workflows.layout_discovery import LayoutDiscoveryDialog
from openaudiocopy.ui.workflows.lyrics import LyricsDialog, LyricsSearchDialog
from openaudiocopy.ui.workflows.range_extraction import show_range
from openaudiocopy.ui.workflows.split_audio import show_split
from openaudiocopy.ui.workflows.submit_metadata import (
    submission_available,
    submit_metadata,
)
from openaudiocopy.ui.workspace_services import WorkspaceServices

if TYPE_CHECKING:
    from openaudiocopy.ui.main_window import MainWindow


from openaudiocopy.external.gd3.soap import GD3Credentials


class WindowController(QObject):
    def __init__(
        self,
        window: MainWindow,
        *,
        settings: Preferences | None = None,
        library_path: Path | None = None,
    ) -> None:
        super().__init__(window)

        self.window = window
        # A GD3 sign-in lasts for this session, and only while the account saved
        # in GD3 Options is still the one it was entered over.
        self.gd3_credentials: GD3Credentials | None = None
        self.gd3_saved_account_at_sign_in = ("", "")
        self.settings = settings if settings is not None else default_preferences()
        if self.settings.path is None:
            raise ValueError("The main window requires an explicit preferences file")

        self.profiles = ProfileStore(
            self.settings.path.parent / "profiles", self.settings
        )
        self.persistence = PersistenceController(
            window,
            self.profiles,
            self._refresh_profiles,
            self._apply_library_record,
            library_path,
        )

        # Every web request goes through this transport and its proxy route;
        # the virtual workspace replaces the resources with a closed transport.
        self.proxy_password_prompt = ProxyPasswordPrompt(window.show_dialog, window)
        self.ctdb_submission_review = CTDBSubmissionReview(window.show_dialog, window)
        self.proxy = ProxyRoute(self._proxy_server, self.proxy_password_prompt)
        self.resources = ResourceClient(
            HttpxTransport(self.proxy),
            ResponseCache(self.settings.path.parent / "cache" / "responses.sqlite3"),
        )
        self.accuraterip = AccurateRipProvider(self.resources)
        self.drive_offsets = OffsetStore(self.settings.path.parent / "drive-offsets")
        # Drive Options values saved for each drive; see devices/drive_settings.py.
        self.drive_settings = DriveSettingsStore(
            self.settings.path.parent / "drive-settings"
        )
        self.ctdb = CTDBProvider(self.resources)
        self.engine = EngineBridge(self)
        self.workspaces = WorkspaceServices(self.engine, self)
        self.workspaces.notice.connect(
            lambda message: self.window.statusBar().showMessage(message)
        )
        self.workspaces.select(self.settings.path.parent)
        self._normal_resources = self.resources
        self._normal_library_path = library_path
        self._normal_offsets = self.drive_offsets
        self._normal_drive_settings = self.drive_settings
        # Shutting down after an extraction; the virtual workspace only reports it.
        self.power: PowerControl = SystemPower()
        self._normal_power = self.power
        self.virtual_workspace: DemoWorkspace | None = None
        self._pending_virtual: tuple[str, Scenario] | None = None
        self._virtual_selection = QTimer(self)
        self._virtual_selection.setSingleShot(True)
        self._virtual_selection.timeout.connect(self._load_pending_virtual)
        self.audio_drive: AudioDrive | None = None
        self.hardware = HardwareService()
        self.drive_names = DriveNames(self.settings.path.parent / "drive-names.cfg")
        self._normal_drive_names = self.drive_names
        self.drive_capabilities = CapabilityStore(
            self.settings.path.parent / "drive-capabilities"
        )
        self._normal_capabilities = self.drive_capabilities
        self.engine.completed.connect(self._extraction_completed)
        self.engine.completed.connect(self._notify_extraction)
        self.extractions = ExtractionController(self)

        self.disc = Disc()
        self.gap_handling = GapHandling.PREVIOUS
        self._last_output_directory: Path | None = None
        self.playback = PlaybackController(self)
        self.media = MediaController(self)
        self.insertion = InsertionController(self)
        self.hidden_audio = HiddenAudioController(self)
        self.workspaces.changed.connect(self.media.refresh_controls)
        self.workspaces.changed.connect(self._refresh_numbering)
        self.window.table.lyrics_requested.connect(self._edit_lyrics)
        self.window.cover.save_requested.connect(lambda: save_cover_image(self))
        self.window.cover.search_requested.connect(lambda: get_new_cover(self))
        self.window.model.output_preset = self._estimated_preset

        # The loaded CD's library entry follows its CD information.
        self.library_sync = LibrarySync(
            lambda: self.disc,
            self._library_record,
            self.persistence.library_location,
            self,
        )
        self.library_sync.failed.connect(
            lambda _disc, error: self.window.statusBar().showMessage(
                f"Could not save the CD information: {error}"
            )
        )
        # The information Clear Actual CD Information removed, for Undo.
        self._cleared: tuple[Disc, Disc] | None = None
        self._refresh_undo()

        self._refresh_profiles()
        self.refresh_metadata_provider()
        self.window.drive.provider_selected.connect(self.select_metadata_provider)
        self.window.drive.provider_options_requested.connect(self.show_provider_options)

    def _proxy_server(self) -> ProxyServer | None:
        # Read on each request, so saved changes apply to the next one.
        return proxy_server(self.settings.snapshot)

    def _playback_options(self) -> None:
        try:
            from openaudiocopy.ui.workflows.playback_options import (
                PlaybackOptionsDialog,
            )
        except ImportError as error:
            self._message("Playback Options", f"Audio output is unavailable: {error}")
            return
        self.window.show_dialog(
            PlaybackOptionsDialog(self.playback.service, self.settings, self.window)
        )

    def refresh_metadata_provider(self) -> None:
        self.window.drive.set_metadata_provider(
            str(self.settings.get("metadata/provider/name"))
        )
        self._refresh_submission()

    def _refresh_submission(self) -> None:
        # As in EAC, only a provider that takes CD information can be sent it.
        available = submission_available(self)
        self.window.menus.actions["submit_metadata"].setEnabled(available)
        self.window.drive.buttons["submit"].setEnabled(available)

    def select_metadata_provider(self, identifier: str) -> None:
        if not provider_info(identifier).available:
            return
        try:
            self.settings.update({"metadata/provider/name": identifier})
        except (OSError, ValueError) as error:
            self._message("Database Options", str(error))
        self.refresh_metadata_provider()

    def show_provider_options(self) -> None:
        """The selected provider's options; OK saves them straight away."""
        identifier = str(self.settings.get("metadata/provider/name"))
        if self.window.closing or not has_options(identifier):
            return

        values = {key: self.settings.get(key) for key in PROVIDER_OPTIONS[identifier]}
        dialog = ProviderOptionsDialog(identifier, values, self.window)

        def save() -> None:
            try:
                self.settings.update(dialog.values())
            except (OSError, ValueError) as error:
                self._message(dialog.windowTitle(), str(error))

        dialog.accepted.connect(save)
        self.window.show_dialog(dialog)

    def _configuration_wizard(self) -> None:
        if self.playback.handoff(self._configuration_wizard):
            return
        if self.workspaces.busy or self.window.closing:
            return
        service = self.setup_service()
        dialog = ConfigurationWizard(
            self.window,
            service=service,
            eac_imports=EacImports(
                profile=self.persistence.import_profile,
                database=self.persistence.import_database,
            ),
        )

        def applied() -> None:
            if dialog.beginner_turned_on:
                # After the wizard saved its drives, so that an offset it
                # found in AccurateRip keeps the drive's choices.
                try:
                    save_group(self.beginner_drive_files(service.original.settings))
                except (ValueError, OSError) as error:
                    self._message("Configuration Wizard", str(error))
            apply_preferences(self.settings)
            self.refresh_metadata_provider()
            if isinstance(self.audio_drive, HardwareDrive):
                # Keep the current layout and unsaved album edits intact.
                record = next(
                    (
                        item.features
                        for item in dialog.configured_drives
                        if item.identity == self.audio_drive.identity
                    ),
                    None,
                )
                if record is not None:
                    self.audio_drive = configure(self.audio_drive, record)
            self.media.update_discovered_drives(dialog.discovered_drives)

        dialog.accepted.connect(applied)
        self.window.show_dialog(dialog)

    def setup_service(self) -> SetupService:
        workspace = self.virtual_workspace
        return SetupService(
            self.settings,
            workspace.hardware if workspace else self.hardware,
            self.drive_capabilities,
            self.drive_offsets,
            self.accuraterip,
            self.drive_names,
            prepare_drive=workspace.prepare_drive if workspace else lambda drive: drive,
        )

    def offer_setup(self) -> None:
        if not self.settings.get("general/setup_completed"):
            self._configuration_wizard()

    def show_startup_notices(self, *, offer_setup: bool) -> None:
        """The beta notice, then the configuration wizard if setup is not done."""
        if not self.settings.get(SHOW_BETA_NOTICE):
            if offer_setup:
                self.offer_setup()
            return

        dialog = BetaNoticeDialog(self.settings, self.window)
        self.window.show_dialog(dialog)
        if offer_setup:
            dialog.finished.connect(self.offer_setup)

    def execute(self, command: str) -> None:
        from openaudiocopy.ui.workflows.cdtext_files import (
            show_cdt_export,
            show_cdt_import,
        )
        from openaudiocopy.ui.workflows.compare_audio import show_comparison
        from openaudiocopy.ui.workflows.convert_audio import show_conversion
        from openaudiocopy.ui.workflows.copy_disc import (
            show_copying,
            show_writer_calibration,
        )
        from openaudiocopy.ui.workflows.edit_audio import show_editor
        from openaudiocopy.ui.workflows.loudness import show_loudness
        from openaudiocopy.ui.workflows.metadata_export import (
            ExportFormat,
            show_library_export,
            show_metadata_export,
        )
        from openaudiocopy.ui.workflows.record_audio import show_recording
        from openaudiocopy.ui.workflows.tag_files import show_tag_editor
        from openaudiocopy.ui.workflows.tao_images import show_tao_images
        from openaudiocopy.ui.workflows.verify_rips import show_verify_rips
        from openaudiocopy.ui.workflows.write_disc import show_writing

        handlers = {
            "process_wav": lambda: show_editor(self),
            "record_wav": lambda: show_recording(self),
            "write_disc": lambda: show_writing(self),
            "copy_disc": lambda: show_copying(self),
            "writer_calibration": lambda: show_writer_calibration(self),
            "loop_record": lambda: show_recording(self, loop=True),
            "tag_files": lambda: show_tag_editor(self),
            "replay_gain": lambda: show_loudness(self),
            "verify_rips": lambda: show_verify_rips(self),
            "compare_wavs": lambda: show_comparison(self),
            "remove_tao_gaps": lambda: show_tao_images(self),
            "compress_wavs": lambda: show_conversion(self),
            "decompress": lambda: show_conversion(self, decompress=True),
            "quit": self.window.close,
            "split_with_gaps": lambda: show_split(self, SplitMode.WITH_GAPS),
            "split_corrected": lambda: show_split(self, SplitMode.CORRECTED),
            "split_without_gaps": lambda: show_split(self, SplitMode.WITHOUT_GAPS),
            "split_indices": lambda: show_split(self, SplitMode.INDICES),
            "playback_options": self._playback_options,
            "demo_disc": self.load_demo,
            "virtual_disc": self.choose_virtual,
            "hardware_drives": self.load_hardware,
            "empty_disc": self.clear_disc,
            "select_all": lambda: self.window.model.check_all(True),
            "invert_selection": self.window.model.invert_checks,
            "rename": self.window.table.rename_current,
            "sort_number": lambda: self.window.model.sort(Column.TRACK),
            "sort_title": lambda: self.window.model.sort(Column.TITLE),
            "sort_length": lambda: self.window.model.sort(Column.LENGTH),
            "shuffle": self._shuffle,
            "clear_metadata": self._clear_metadata,
            "undo_clear": self._undo_clear,
            "copy_metadata": self._copy_metadata,
            "paste_metadata": self._paste_metadata,
            "new_profile": self._new_profile,
            "save_profile": self._save_profile,
            "load_profile": self._load_profile,
            "delete_profile": self._delete_profile,
            "import_profile": self.persistence.import_profile,
            "import_database": self.persistence.import_database,
            "browse_database": self.persistence.browse_database,
            "batch_metadata": self.persistence.batch_metadata,
            "export_text": lambda: show_metadata_export(
                self, export_format=ExportFormat.TEXT
            ),
            "export_db_text": lambda: show_metadata_export(
                self, export_format=ExportFormat.DB_TEXT
            ),
            "export_csv": lambda: show_metadata_export(
                self, export_format=ExportFormat.CSV
            ),
            "export_cdplayer": lambda: show_metadata_export(
                self, export_format=ExportFormat.CDPLAYER_INI
            ),
            "export_library_db_text": lambda: show_library_export(self),
            "export_library_cdplayer": lambda: show_library_export(
                self, export_format=ExportFormat.CDPLAYER_INI
            ),
            "import_cdplayer": lambda: import_cdplayer_ini(self),
            "get_lyrics": self._get_lyrics,
            "detect_gaps": self._detect_gaps,
            "test_gaps": self._test_gaps,
            "hidden_audio": lambda: show_hidden_audio(self),
            "pre_emphasis": lambda: show_emphasis(self),
            "get_metadata": lambda: show_metadata(self.window),
            "submit_metadata": lambda: submit_metadata(self),
            "print_disc_label": lambda: print_disc_label(self),
            "get_cdtext": lambda: show_metadata(self.window, disc_source=True),
            "import_cdt": lambda: show_cdt_import(self),
            "export_cdt": lambda: show_cdt_export(self),
            "cd_information": self._cd_information,
            "extended_information": self._extended_information,
            "accuraterip_submit": lambda: self.window.show_dialog(
                AccurateRipSubmissionDialog(self.window, track_count=0)
            ),
            "wizard": self._configuration_wizard,
            "compression_queue": lambda: self.window.show_dialog(
                CompressionQueueDialog(
                    self.window, queue=self.workspaces.current.encoders
                )
            ),
            "saved_extractions": self.extractions.show_saved,
            "accuraterip_configure": self.show_drive_offset,
            "about": self._about,
            "help": self._help,
            **{
                link.command: lambda url=link.url: self._open_link(url)
                for link in INTERNET_LINKS
            },
            "open_settings_folder": lambda: self.persistence.open_app_folder(
                "settings"
            ),
            "open_library_folder": lambda: self.persistence.open_app_folder("library"),
            "open_cache_folder": lambda: self.persistence.open_app_folder("cache"),
        }

        if command in handlers:
            handlers[command]()
        elif command.startswith("settings_"):
            from openaudiocopy.ui.drive_options import drive_sheet

            category = command.removeprefix("settings_")
            drive = None
            if category == "drive":
                try:
                    drive = drive_sheet(self)
                except (ValueError, OSError) as error:
                    self._message("Drive Options", str(error))
                    return
            dialog = SettingsDialog(
                category,
                self.window,
                settings=self.settings,
                drive=drive,
                beginner_drive_files=self.beginner_drive_files,
            )
            dialog.accepted.connect(self.refresh_metadata_provider)
            dialog.accepted.connect(self._apply_saved_read_features)
            # Compr. Size follows the output presets.
            dialog.accepted.connect(self.window.model.refresh)
            self.window.show_dialog(dialog)
        elif command.startswith("range_"):
            self._copy_range(compressed=command.endswith("_compressed"))
        elif command.startswith("cue_"):
            self._create_cue(command)
        elif (
            command.startswith(
                ("copy_", "test_copy_", "image_", "test_image_", "catalog_", "indices_")
            )
            or command == "test_tracks"
        ) and command != "copy_disc":
            self._extract(command)
        elif command.startswith("gaps_"):
            self.gap_handling = {
                "gaps_leave": GapHandling.LEAVE_OUT,
                "gaps_previous": GapHandling.PREVIOUS,
                "gaps_next": GapHandling.NEXT,
            }[command]
            if self.audio_drive is not None:
                self._refresh_gaps(self.audio_drive.layout)
        elif command in (
            "title_case",
            "lower_case",
            "trim_spaces",
            "split_artist",
            "swap_artist",
        ):
            self._transform_metadata(command)
        elif command in ("clear_read_crc", "clear_test_crc", "clear_both_crcs"):
            for track in self.disc.tracks:
                if command != "clear_test_crc":
                    track.copy_crc = ""

                if command != "clear_read_crc":
                    track.test_crc = ""

            self.window.model.refresh()
        else:
            self.unavailable(command)

    def beginner_drive_files(
        self, general: SettingsSnapshot
    ) -> tuple[tuple[Path, bytes], ...]:
        """The drive records turning beginner mode on changes, in this workspace."""
        from openaudiocopy.application.beginner import (
            DriveStores,
            beginner_drive_files,
        )
        from openaudiocopy.ui.workflows.recorders import writer_offsets

        stores = DriveStores(
            settings=self.drive_settings,
            offsets=self.drive_offsets,
            writers=writer_offsets(self),
        )
        return beginner_drive_files(general, stores)

    def load_demo(self) -> None:
        self.load_virtual()

    def clear_disc(self) -> None:
        self._cancel_virtual_selection()
        if self.playback.handoff(self.clear_disc):
            return
        if self.workspaces.busy:
            return

        self._use_workspace(None)
        self.audio_drive = None
        self._set_disc(Disc())
        self.media.forget()

    def _use_workspace(self, workspace: DemoWorkspace | None) -> None:
        # The loaded CD's last changes go to the library it came from, before
        # the drive and library change.
        self.library_sync.check()
        assert self.settings.path is not None
        queue_root = (
            workspace.library_path.parent if workspace else self.settings.path.parent
        )
        self.workspaces.select(queue_root)
        self.virtual_workspace = workspace
        self.drive_names = (
            DriveNames(workspace.library_path.parent / "drive-names.cfg")
            if workspace
            else self._normal_drive_names
        )
        self.resources = workspace.resources if workspace else self._normal_resources
        self.persistence.library_path = (
            workspace.library_path if workspace else self._normal_library_path
        )
        self.drive_capabilities = (
            workspace.capabilities if workspace else self._normal_capabilities
        )
        self.drive_offsets = workspace.offsets if workspace else self._normal_offsets
        self.drive_settings = (
            DriveSettingsStore(workspace.offsets.directory.parent / "drive-settings")
            if workspace
            else self._normal_drive_settings
        )
        self.power = VirtualPower() if workspace else self._normal_power
        self.accuraterip = AccurateRipProvider(self.resources)
        self.ctdb = CTDBProvider(self.resources)

    def load_virtual(
        self,
        album_key: str = "horizons",
        scenario: Scenario = Scenario.CLEAN,
    ) -> None:
        if self.window.closing or self.workspaces.closed:
            return
        self._pending_virtual = (album_key, scenario)
        self._load_pending_virtual()

    def _cancel_virtual_selection(self) -> None:
        self._virtual_selection.stop()
        self._pending_virtual = None

    def _load_pending_virtual(self) -> None:
        self._virtual_selection.stop()
        if self.workspaces.closed:
            self._cancel_virtual_selection()
            return
        if self._pending_virtual is None:
            return
        if self.window.closing or self.workspaces.busy:
            # Keep the request while startup cleanup or other workspace work owns
            # the services, including a close prompt the user may cancel. A short
            # task may finish between activity notifications.
            self._virtual_selection.start(100)
            return
        if self.playback.handoff(self._load_pending_virtual):
            return

        album_key, scenario = self._pending_virtual
        self._cancel_virtual_selection()
        assert self.settings.path is not None
        try:
            workspace = open_workspace(
                self.settings.path.parent / "virtual-workspace",
                album_by_key(album_key),
                scenario,
            )
        except (OSError, ValueError) as error:
            self._message("Virtual CD drive", str(error))
            return
        self.load_drive(
            workspace.drive, workspace=workspace, record=workspace.load_record()
        )
        if not is_offset_test_disc(workspace.drive.layout):
            self.window.profiles.notice.setText(
                f"Virtual CD · {scenario.value} · Offline sample services"
            )

    def choose_virtual(self) -> None:
        from openaudiocopy.ui.workflows.virtual_disc import VirtualDiscDialog

        if self.workspaces.busy or self.window.closing:
            return
        dialog = VirtualDiscDialog(self.window)
        if self.virtual_workspace is not None:
            workspace = self.virtual_workspace
            dialog.media_controls.setVisible(True)

            def change_media(action: str) -> None:
                workspace.backend.simulate_media_change(action)
                dialog.reject()
                self.media.poll()

            dialog.media_change_requested.connect(change_media)
            dialog.album.setCurrentIndex(dialog.album.findData(workspace.album.key))
            dialog.scenario.setCurrentIndex(
                dialog.scenario.findData(workspace.scenario.name)
            )
        dialog.accepted.connect(
            lambda: self.load_virtual(
                dialog.album.currentData(),
                Scenario[dialog.scenario.currentData()],
            )
        )
        self.window.show_dialog(dialog)

    def load_hardware(self) -> None:
        if self.playback.handoff(self.load_hardware):
            return
        if self.workspaces.busy:
            return

        dialog = HardwareDialog(
            self.hardware,
            self.window,
            store=self._normal_capabilities,
            names=self._normal_drive_names,
            restore_speed=read_speed(self.settings).requested_kbps,
        )

        def loaded() -> None:
            if dialog.selected_drive is not None:
                self.load_drive(dialog.selected_drive)
                self.media.update_discovered_drives(dialog.discovered_drives)

        dialog.accepted.connect(loaded)
        self.window.show_dialog(dialog)

    def show_drive_features(
        self,
        *,
        on_complete: Callable[[], None] | None = None,
        stage: Callable[[DriveRecord], None] | None = None,
        vendor: bool | None = None,
    ) -> None:
        """Open Detect Read Features. With `stage`, from Drive Options, Apply
        hands the result to the sheet instead of saving it. `vendor` allows
        vendor commands; without it the drive's saved choice applies."""
        if self.playback.handoff(
            lambda: self.show_drive_features(
                on_complete=on_complete, stage=stage, vendor=vendor
            )
        ):
            return
        if self.workspaces.busy or self.window.closing:
            return
        if not isinstance(self.audio_drive, HardwareDrive):
            if self.drive_identity is not None:
                # A drive is selected, but its disc is no audio CD.
                self._message(
                    "Detect Read Features",
                    "Insert an audio CD to detect this drive's read features.",
                )
            else:
                self.load_hardware()
            return
        drive = self.audio_drive
        dialog = DriveFeaturesDialog(
            drive,
            self.drive_capabilities,
            self.window,
            restore_speed=read_speed(self.drive_snapshot(drive)).requested_kbps,
            stage=stage,
            start=True,
            vendor=(
                vendor
                if vendor is not None
                else bool(self.drive_snapshot(drive).get("drive/read/vendor_commands"))
            ),
        )

        def apply() -> None:
            if (
                dialog.configured_drive is not None
                and self.audio_drive is drive
                and not self.window.closing
            ):
                self.audio_drive = dialog.configured_drive

                if (
                    on_complete is not None
                    and self.audio_drive is not None
                    and self.audio_drive.info.supports_fresh_reads
                ):
                    configured = self.audio_drive

                    def resume() -> None:
                        if self.audio_drive is configured and not self.window.closing:
                            on_complete()

                    QTimer.singleShot(0, self.window, resume)
                elif on_complete is not None:
                    self.window.profiles.notice.setText(
                        "Cache handling is still unconfirmed. "
                        "Secure extraction was not started."
                    )

        dialog.accepted.connect(apply)
        self.window.show_dialog(dialog, media_id=drive.layout.media_id)
        if on_complete is not None:
            dialog.status.setText(
                "Detect the drive's features before secure extraction."
            )

    def show_c2_examination(self) -> None:
        """Open Examine C2 Feature, which scans the loaded disc at once."""
        if self.playback.handoff(self.show_c2_examination):
            return
        if self.workspaces.busy or self.window.closing:
            return
        drive = self.audio_drive
        if not isinstance(drive, HardwareDrive):
            self._message(
                "Examine C2 Feature",
                "Insert a damaged audio CD to examine this drive's C2 feature.",
            )
            return

        dialog = C2FeatureDialog(drive, self.window)
        self.window.show_dialog(dialog, media_id=drive.layout.media_id)

    def prepare_secure_read(self, resume: Callable[[], None]) -> bool:
        """Offer missing drive setup before opening output or extraction dialogs."""
        drive = self.audio_drive
        if not isinstance(drive, HardwareDrive):
            return True

        reading = self.reading(drive)
        if not reading.mode.secure or drive.info.supports_fresh_reads:
            return True

        self.show_drive_features(on_complete=resume)
        return False

    def load_drive(
        self,
        drive: AudioDrive,
        *,
        workspace: DemoWorkspace | None = None,
        record: DiscRecord | None = None,
    ) -> None:
        self._cancel_virtual_selection()
        if self.playback.handoff(
            lambda: self.load_drive(drive, workspace=workspace, record=record)
        ):
            return
        if self.workspaces.busy:
            return

        self._use_workspace(workspace)
        self.audio_drive = self._with_audio_reading(drive)
        # EAC's offset test CD is for measuring offsets: it has a name, and no
        # service knows it, so nothing is looked up for it.
        offset_cd = is_offset_test_disc(drive.layout)
        if offset_cd:
            title = OFFSET_CD_NAME
        elif drive.info.virtual:
            title = UNTITLED_VIRTUAL_DISC
        else:
            title = UNTITLED_DISC
        self._set_disc(
            Disc(
                title=title,
                artist=VIRTUAL_DISC_ARTIST if drive.info.virtual else "",
                metadata_defaults={
                    "track_number_start": 1,
                    "various_artists": False,
                    "category": "misc",
                },
                tracks=[
                    Track(
                        source.number,
                        "Offset test" if offset_cd else f"Track {source.number:02d}",
                        start_frames=int(source.start),
                        length_frames=int(source.sectors),
                        gap_frames=(
                            source.start - source.pregap_start
                            if source.pregap_known
                            else None
                        ),
                        pre_emphasis=source.emphasis.toc,
                    )
                    for source in drive.layout.tracks
                    if source.kind == TrackKind.AUDIO
                ],
            )
        )
        self.window.drive.selector.setItemText(0, drive.info.name)
        self._refresh_gaps(drive.layout)
        if offset_cd:
            notice = (
                "EAC's offset test CD · Measure it in Drive Options → Offset / "
                "Speed → Detect read sample offset correction"
            )
        elif drive.info.virtual:
            notice = "Virtual audio · WAV extraction available"
        else:
            notice = "Audio CD · WAV extraction available"
        self.window.profiles.notice.setText(notice)
        if isinstance(drive, HardwareDrive):
            self.media.loaded(drive)
        else:
            self.media.forget()

        if record is not None:
            self._apply_library_record(record)
        self.insertion.loaded(known=record is not None or offset_cd)

    @property
    def drive_identity(self) -> HardwareIdentity | None:
        """The selected drive, which its own settings are saved under.

        It is known with or without an audio CD in the drive, so Drive Options
        always shows and saves the same drive's values.
        """
        drive = self.audio_drive
        if isinstance(drive, HardwareDrive):
            # The loaded CD's drive is authoritative, even without an identity,
            # so an unidentified drive never takes another drive's records.
            return drive.identity
        return self.media.drive_identity

    def drive_snapshot(self, drive: AudioDrive | None = None) -> SettingsSnapshot:
        """Drive Options values for a drive: its own, over the general ones.

        Without a drive given, the selected drive's.
        """
        if drive is None:
            identity = self.drive_identity
        else:
            identity = drive.identity if isinstance(drive, HardwareDrive) else None
        try:
            values = self.drive_settings.load(identity)
        except (OSError, ValueError) as error:
            self.window.profiles.notice.setText(
                f"This drive's own settings could not be read: {error}"
            )
            values = {}
        return self.settings.snapshot.with_changes(values)

    def reading(self, drive: AudioDrive, *, cue_only: bool = False) -> ReadingSettings:
        """How to read from a drive, with its own Drive Options values."""
        return reading_settings(
            self.drive_snapshot(drive), drive, self.drive_offsets, cue_only=cue_only
        )

    def _detected_features(self) -> DriveRecord | None:
        """The selected drive's saved detection, when there is a readable one."""
        identity = self.drive_identity
        if identity is None:
            return None
        try:
            return self.drive_capabilities.load(identity)
        except OSError:
            return None

    def _apply_saved_read_features(self) -> None:
        """Hand feature choices saved in Drive Options to the loaded drive."""
        record = self._detected_features()
        if record is not None and isinstance(self.audio_drive, HardwareDrive):
            self.audio_drive = configure(self.audio_drive, record)
        if self.audio_drive is not None:
            self.audio_drive = self._with_audio_reading(self.audio_drive)

    def _with_audio_reading(self, drive: AudioDrive) -> AudioDrive:
        """The drive set to read with its Drive read command and sample layout."""
        if not isinstance(drive, HardwareDrive):
            return drive
        snapshot = self.drive_snapshot(drive)
        reading = audio_reading(snapshot)
        if snapshot.get("drive/read/vendor_commands") and drive.identity is not None:
            # A vendor command Detect Read Features found for the lead-out.
            try:
                saved = self.drive_capabilities.load(drive.identity)
            except OSError, ValueError:
                saved = None
            if saved is not None:
                reading = replace(
                    reading, lead_out_method=saved.detection.lead_out_method
                )
        reads_cd_text = bool(snapshot.get("drive/read/cd_text"))
        return drive.with_audio_reading(reading).with_cd_text(reads_cd_text)

    def show_read_command_detection(
        self, vendor: bool, apply: Callable[[ReadMethod], None]
    ) -> None:
        """Autodetect read command, for the CD in the selected drive."""
        from openaudiocopy.ui.workflows.read_command_detection import (
            ReadCommandDetectionDialog,
        )

        if self.workspaces.busy or self.window.closing:
            return
        drive = self.audio_drive
        if not isinstance(drive, HardwareDrive):
            self._message(
                "Autodetect read command",
                "Insert an audio CD to detect this drive's read command.",
            )
            return
        dialog = ReadCommandDetectionDialog(
            drive, vendor=vendor, apply=apply, parent=self.window
        )
        dialog.start()
        dialog.open()

    def show_offset_detection(
        self,
        runs: list[str],
        apply: Callable[[OffsetDetection], None],
        typed_read: int | None = None,
    ) -> None:
        """EAC's Detect read sample offset correction, for the CD in the drive.

        typed_read is a read offset typed in Drive Options and not saved yet.
        """
        from openaudiocopy.ui.workflows.offset_detection import OffsetDetectionDialog

        if self.workspaces.busy or self.window.closing:
            return
        drive = self.audio_drive
        if not isinstance(drive, HardwareDrive) or drive.identity is None:
            self._message(
                "Detect read sample offset correction",
                "Insert an audio CD known to AccurateRip, or EAC's offset test CD, "
                "to detect this drive's sample offset.",
            )
            return
        try:
            record = self.drive_offsets.load(drive.identity) or DriveOffset(
                drive.identity
            )
        except (OSError, ValueError) as error:
            self._message("Detect read sample offset correction", str(error))
            return

        disc = self.disc
        named = disc.title not in ("", UNTITLED_DISC, UNTITLED_VIRTUAL_DISC)
        album = f"{disc.artist} / {disc.title}" if named else ""
        dialog = OffsetDetectionDialog(
            drive,
            record,
            self.accuraterip,
            FetchMode.ONLINE,
            album=album,
            burned_with=self._offset_cd_burn(drive),
            typed_read=typed_read,
            runs=runs,
            apply=apply,
            parent=self.window,
        )
        self.window.show_dialog(dialog, media_id=drive.layout.media_id)

    def _offset_cd_burn(self, drive: HardwareDrive) -> int | None:
        """The write offset OAC burned this drive's offset test CD with, from
        its own write reports, when it did and they agree."""
        workspace = self.virtual_workspace
        if workspace is not None:
            reports = workspace.writer.root / "jobs"
            recorder = workspace.writer.recorder.identifier
        else:
            reports = library_directory() / "writing"
            recorder = drive.info.identifier
        return burned_with(offset_test_burns(reports), recorder)

    def show_drive_offset(
        self, *, saved: Callable[[DriveOffset], None] | None = None
    ) -> None:
        """Configure the selected drive's read offset.

        Looking up the published offset and typing one need no disc;
        calibration reads the audio CD in the drive, when there is one.
        saved receives the record Save stores, for an open Drive Options.
        """
        if self.playback.handoff(lambda: self.show_drive_offset(saved=saved)):
            return
        if self.workspaces.busy:
            return
        identity = self.drive_identity
        if identity is None:
            self._message(
                "Configure AccurateRip",
                "Select a CD drive to configure its offset.",
            )
            return
        disc = self.audio_drive if isinstance(self.audio_drive, HardwareDrive) else None
        info = disc.info if disc is not None else self.media.selected_info
        dialog = DriveOffsetDialog(
            identity,
            info.name if info is not None else identity.model,
            disc,
            self.drive_offsets,
            self.accuraterip,
            self.window,
            burned_with=self._offset_cd_burn(disc) if disc is not None else None,
        )
        if saved is not None:
            dialog.accepted.connect(
                lambda: saved(dialog.record) if dialog.record is not None else None
            )
        self.window.show_dialog(
            dialog, media_id=disc.layout.media_id if disc is not None else None
        )

    def _plan_output(
        self,
        destination: Path,
        *,
        image: bool = False,
        output_mode: OutputMode = OutputMode.TRACKS,
        selection: SampleRange | None = None,
        range_name: str = "Range",
        cue: bool = False,
        gap_policy: GapPolicy | None = None,
        cue_only: bool = False,
        compressed: bool = False,
        operation: ExtractionOperation = ExtractionOperation.COPY,
        kept: frozenset[int] = frozenset(),
    ) -> ExtractionPlan:
        drive = self.audio_drive
        if drive is None:
            raise ValueError("No audio source is loaded")

        if self.workspaces.busy:
            raise RuntimeError("An extraction is already running")

        # Tracks whose existing files the user chose to keep are not read.
        selected = [
            track.number
            for track in self.disc.tracks
            if (image or cue_only or track.checked) and track.number not in kept
        ]
        titles = {track.number: track.title for track in self.disc.tracks}
        reading = self.reading(drive, cue_only=cue_only)
        settings = ExtractionSettings(
            read_offset_frames=reading.correction,
            offset_description=reading.offset_description,
            overread=reading.overread,
            speed=reading.speed,
            lock_tray=bool(self.settings.get("extraction/lock_tray")),
            eject_when_read=bool(self.settings.get("general/eject")),
            gap_policy=self.gap_handling.policy,
            missing_samples=(
                MissingSamples.PAD_SILENCE
                if self.settings.get("extraction/fill_missing_samples")
                else MissingSamples.OMIT
            ),
            sync_track_junctions=bool(
                self.settings.get("extraction/sync_track_junctions")
            ),
            use_accuraterip=bool(
                self.drive_snapshot(drive).get("drive/offset/accuraterip")
            ),
            use_ctdb=operation.writes_audio
            and bool(self.settings.get("verification/ctdb")),
            allow_ctdb_repair=operation.writes_audio
            and bool(self.settings.get("verification/ctdb_repair")),
            read_mode=reading.mode,
            secure=reading.secure,
            policy=reading.policy,
        )
        if gap_policy is not None:
            settings = replace(settings, gap_policy=gap_policy)
        encodings = (
            tuple(p for p in self.settings.output_presets if p.enabled)
            if compressed
            else ()
        )
        if compressed and not encodings:
            raise ValueError("Enable at least one output preset in Compression Options")
        return make_plan(
            drive.info,
            drive.layout,
            selected,
            titles,
            destination,
            settings,
            operation=operation,
            output_mode=OutputMode.IMAGE if image else output_mode,
            selection=selection,
            range_name=range_name,
            normalization=normalization_settings(self.settings.snapshot),
            trim_silence=bool(self.settings.get("extraction/trim_silence")),
            report_checksum=bool(self.settings.get("tools/report_checksum")),
            private_report_paths=bool(self.settings.get("tools/private_report_paths")),
            write_report=bool(self.settings.get("tools/write_report")),
            report_frames=bool(self.settings.get("general/display_frames")),
            eac_log_compatibility=bool(
                self.settings.get("tools/eac_log_compatibility")
            ),
            catalog=catalog_settings(self.settings.snapshot)
            if output_mode == OutputMode.CATALOG
            else None,
            create_cue=cue,
            playlist=PlaylistSettings(
                enabled=bool(self.settings.get("tools/playlist")),
                extended=bool(self.settings.get("tools/playlist_extended")),
                utf8=bool(self.settings.get("tools/playlist_utf8")),
            ),
            cue_metadata=CueMetadataSettings(
                include_text=bool(self.settings.get("tools/cue_cd_text")),
                read_codes=bool(self.settings.get("tools/cue_codes")),
            ),
            cue_encoding=CueEncoding(str(self.settings.get("tools/cue_encoding"))),
            id3=id3_settings(self.settings.snapshot),
            comment=comment_settings(self.settings.snapshot),
            cover_name=(
                str(self.settings.get("id3/cover_name"))
                if self.settings.get("id3/cover_to_folder")
                else ""
            ),
            album=AlbumMetadata(self.disc.title, self.disc.artist),
            performers={track.number: track.artist for track in self.disc.tracks},
            composers={track.number: track.composer for track in self.disc.tracks},
            encodings=encodings,
            keep_wave=operation.writes_audio
            and bool(self.settings.get("encoding/keep_wave")),
            encoding_workers=int(self.settings.get("encoding/workers")),
            naming=naming_settings(
                self.settings.snapshot, various_artists=self.disc.various_artists
            ),
            naming_metadata=NamingMetadata(
                year=self.disc.year,
                genre=self.disc.genre,
                composer=self.disc.composer,
                performer=self.disc.performer,
                comment=self.disc.comment,
                category=self.disc.category,
                disc_id=f"{cddb_id(drive.layout):08x}",
                disc_number=self.disc.disc_number,
                disc_count=self.disc.disc_count,
                first_track=self.disc.first_track,
            ),
            track_tags={
                t.number: edit_tag_fields(t.tags, {"COMPOSER": t.composer})
                for t in self.disc.tracks
            },
            tags=AudioTags(
                values=overlay_tags(
                    edit_tag_fields(
                        self.disc.tags,
                        {
                            "GENRE": self.disc.genre,
                            "COMMENT": self.disc.comment,
                            "COMPOSER": self.disc.composer,
                            "BARCODE": self.disc.upc,
                            "DISCNUMBER": (
                                str(self.disc.disc_number)
                                if self.disc.disc_number is not None
                                else ""
                            ),
                            "DISCTOTAL": (
                                str(self.disc.disc_count)
                                if self.disc.disc_count is not None
                                else ""
                            ),
                        },
                    ),
                    (("DATE", self.disc.year),) if self.disc.year else (),
                ),
                pictures=pictures_from_disc(self.disc, self.window.cover.data),
            ),
        )

    def start_extraction(
        self,
        destination: Path,
        *,
        image: bool = False,
        output_mode: OutputMode = OutputMode.TRACKS,
        selection: SampleRange | None = None,
        range_name: str = "Range",
        compressed: bool = False,
        operation: ExtractionOperation = ExtractionOperation.COPY,
    ) -> EngineExtractionDialog:
        """Start extracting.

        Raises ExtractionNotStarted when the user keeps the existing files.
        """

        def planned(kept: frozenset[int] = frozenset()) -> ExtractionPlan:
            return self._plan_output(
                destination,
                image=image,
                output_mode=output_mode,
                selection=selection,
                range_name=range_name,
                cue=operation.writes_audio
                and output_mode
                not in (OutputMode.RANGE, OutputMode.INDICES, OutputMode.CATALOG)
                and (image or bool(self.settings.get("tools/create_cue"))),
                compressed=compressed,
                operation=operation,
                kept=kept,
            )

        plan = planned()
        if self.settings.get("general/ask_overwrite"):
            decision = ask_about_existing(self.window, plan)
            if decision is None or decision.kept >= {
                track.source.number for track in plan.tracks
            }:
                raise ExtractionNotStarted
            if decision.kept:
                plan = planned(decision.kept)
            replace_existing(decision.replaced)
        drive = self.audio_drive
        assert drive is not None
        records = ExtractionRecords(
            path=self.persistence.library_location(),
            disc=record_from_disc(
                self.disc, drive.layout, getattr(self.window.cover, "data", b"")
            ),
        )
        return self.extractions.start(plan, drive, records)

    def _create_cue(self, command: str) -> None:
        if self.window.closing or self.workspaces.busy:
            return
        if self.audio_drive is None:
            self._message("Create CUE Sheet", "Load an audio source first.")
            return
        if unresolved_audio_layout(self.audio_drive.layout, include_indices=True):
            self._detect_gaps(
                include_indices=True,
                on_complete=lambda: self._create_cue(command),
            )
            return

        directory = self._last_output_directory or Path.home()
        if not directory.is_dir():
            directory = Path.home()
        policy = {
            "cue_noncompliant": GapPolicy.PREVIOUS,
            "cue_leftout": GapPolicy.LEAVE_OUT,
            "cue_corrected": GapPolicy.NEXT,
        }.get(command)
        # A sheet names the files an extraction writes: one per output folder,
        # naming its first enabled preset's files, or the WAV files without
        # a preset.
        compressed = any(preset.enabled for preset in self.settings.output_presets)
        try:
            plan = self._plan_output(
                directory,
                image=command == "cue_single",
                cue=True,
                gap_policy=policy,
                cue_only=True,
                compressed=compressed,
            )
        except ValueError as error:
            self._message("Cannot create CUE sheet", str(error))
            return
        if not plan.cue_metadata.read_codes:
            self._save_cues(standalone_cue_sheets(plan), directory)
            return

        drive = self.audio_drive
        dialog = CuePreparationDialog(plan, drive, self.window)

        def prepared() -> None:
            result = dialog.prepared_plan
            if (
                result is not None
                and not self.window.closing
                and self.audio_drive is drive
            ):
                self._save_cues(standalone_cue_sheets(result), directory)

        # The old dialog must finish before a Save As dialog becomes active.
        dialog.accepted.connect(lambda: QTimer.singleShot(0, prepared))
        self.window.show_dialog(dialog, media_id=drive.layout.media_id)
        if not self.playback.handoff(dialog.start):
            dialog.start()

    def _save_cues(self, sheets: tuple[StandaloneCue, ...], directory: Path) -> None:
        if self.window.closing or not sheets:
            return
        (sheet, folder), *remaining = sheets
        proposed = directory / sheet.filename
        if folder and directory.joinpath(*folder).is_dir():
            proposed = directory.joinpath(*folder, sheet.filename)
        filename, _ = QFileDialog.getSaveFileName(
            self.window,
            "Save CUE Sheet",
            str(proposed),
            "CUE sheets (*.cue)",
        )
        if not filename:
            return

        destination = Path(filename)
        dialog = CueSaveDialog(
            sheet,
            destination,
            self.window,
            overwrite=destination.exists(),
        )

        def saved() -> None:
            self._last_output_directory = destination.parent
            self.window.profiles.notice.setText(f"Saved CUE sheet: {destination}")
            # A sheet saved in its own folder leads back to the chosen output
            # folder, below which the next sheet's folder is proposed.
            base = destination.parent
            if folder and base.parts[-len(folder) :] == folder:
                base = base.parents[len(folder) - 1]
            if remaining and not self.window.closing:
                QTimer.singleShot(0, lambda: self._save_cues(tuple(remaining), base))

        self.window.show_dialog(dialog)
        dialog.accepted.connect(saved)
        dialog.start()

    def _notify_extraction(self, result: JobResult) -> None:
        if (
            self.settings.get("general/beep")
            and result.phase in (JobPhase.COMPLETED, JobPhase.FAILED)
            and not self.window.closing
        ):
            QApplication.beep()

    def _extraction_completed(self, result: JobResult) -> None:
        if (
            self.audio_drive is None
            or result.details is not None
            and result.details.layout.media_id != self.audio_drive.layout.media_id
        ):
            return
        by_number = {track.number: track for track in self.disc.tracks}

        for item in result.tracks:
            track = by_number.get(item.number)

            if track is not None:
                track.copy_status = item.status.value
                if result.details is not None and result.details.output_mode in (
                    OutputMode.RANGE,
                    OutputMode.CATALOG,
                ):
                    label = result.details.output_mode.value.title()
                    track.copy_status = f"{label}: {item.status.value}"
                    continue

                read = item.pass_result(ReadPass.COPY) or item.pass_result(
                    ReadPass.TEST
                )
                if read is not None and read.source_peak is not None:
                    tenths = read.source_peak * 1000 // 32767
                    track.peak = f"{tenths // 10}.{tenths % 10} %"
                    if read.missing_ranges:
                        track.peak += " (incomplete)"
                else:
                    track.peak = ""

                for kind, field in (
                    (ReadPass.TEST, "test_crc"),
                    (ReadPass.COPY, "copy_crc"),
                ):
                    read = item.pass_result(kind)
                    if read is not None:
                        setattr(track, field, read.digest.crc32 if read.digest else "")
                if result.operation == ExtractionOperation.TEST_COPY:
                    track.copy_status = f"{item.status.value} · {item.comparison.value}"

        self.window.model.refresh()

    def _library_record(self, disc: Disc) -> DiscRecord | None:
        drive = self.audio_drive
        if drive is None:
            return None
        return record_from_disc(disc, drive.layout, self.window.cover.data)

    def _set_disc(self, disc: Disc) -> None:
        self._cleared = None
        self.disc = disc
        self.window.model.replace(disc.tracks)
        self.window.metadata.set_disc(disc)
        self.window.cover.set_disc(disc)

        available = bool(disc.tracks)
        self.window.drive.set_disc_available(available)
        self.playback.refresh()
        self.window.check_all.setEnabled(available)
        self.window.menus.set_disc_available(available)
        self._refresh_submission()

        demonstration = available and self.audio_drive is None
        self.window.menus.refresh_status(demonstration=demonstration)

        for command, button in self.window.extraction_buttons.items():
            button.setEnabled(available or command == "write_disc")
            mark_unimplemented(
                button, command_reason(command, demonstration=demonstration)
            )

        self.window.profiles.notice.setText("Audio source loaded" if available else "")
        self.selection_changed()
        self._refresh_numbering()
        self._refresh_name_suggestions()
        self.library_sync.reset()
        self._refresh_undo()

    def _refresh_name_suggestions(self) -> None:
        """Artist and composer names to suggest: this disc's, then the saved
        discs' by how often they are used."""
        saved = NameSuggestions()
        path = self.persistence.library_location()
        if path.exists():
            with suppress(OSError, ValueError, sqlite3.Error):
                saved = Library(path).name_suggestions()

        disc = self.disc
        own_artists = [disc.artist, disc.performer, *(t.artist for t in disc.tracks)]
        own_composers = [disc.composer, *(t.composer for t in disc.tracks)]

        def merged(own: list[str], library: tuple[str, ...]) -> tuple[str, ...]:
            names = (name for name in (*own, *library) if len(name.strip()) > 2)
            return tuple(dict.fromkeys(names))

        names = NameSuggestions(
            merged(own_artists, saved.artists),
            merged(own_composers, saved.composers),
        )
        self.window.metadata.set_suggestions(names)
        self.window.table.names = names

    def metadata_edited(self) -> None:
        self.window.metadata.update_disc(self.disc)

    def _apply_library_record(self, record: DiscRecord) -> None:
        tracks = sorted(self.disc.tracks, key=lambda track: track.number)
        if len(tracks) != len(record.tracks) or self.workspaces.busy:
            self._message(
                "Library", "Load a matching disc before applying this information."
            )
            return

        if any(
            source.start is not None and source.start != target.start_frames
            for source, target in zip(record.tracks, tracks, strict=True)
        ):
            self._message(
                "Library", "The library track positions differ from the current disc."
            )
            return

        for key in (
            "title",
            "artist",
            "performer",
            "conductor",
            "ensemble",
            "publisher",
            "year",
            "genre",
            "composer",
            "comment",
            "category",
            "various_artists",
            "upc",
            "extended",
        ):
            value = getattr(record.metadata, key)

            if value is not None:
                setattr(self.disc, key, value)
                self.disc.metadata_defaults.pop(key, None)

        self.disc.disc_number = record.metadata.disc_number
        self.disc.disc_count = record.metadata.disc_count

        if record.metadata.track_number_start is not None:
            self.disc.first_track = record.metadata.track_number_start
            self.disc.metadata_defaults.pop("track_number_start", None)

        self.disc.tags = record.tags
        self.disc.identifiers = record.identifiers
        self.disc.library_id = record.identifier
        self.disc.artwork = record.artwork
        for source, target in zip(record.tracks, tracks, strict=True):
            target.tags = source.tags
            for key in ("title", "artist", "composer", "extended"):
                value = getattr(source, key)

                if value is not None:
                    setattr(target, key, value)

        self.window.metadata.set_disc(self.disc)
        self.window.cover.set_disc(self.disc)

        front = next((a for a in record.artwork if a.role == "front"), None)
        if front is not None:
            self.window.cover.set_cover(front.data)

        self._refresh_numbering()
        # The screen now shows the saved entry.
        self.library_sync.reset()

    def numbering_edited(self, field: str) -> None:
        self.disc.metadata_defaults.pop(field, None)
        self.disc.first_track = self.window.cover.first_track.value()
        self.disc.disc_count = self.window.cover.disc_count.value() or None
        self.disc.disc_number = self.window.cover.disc_number.value() or None
        self._refresh_numbering()

    def _refresh_numbering(self) -> None:
        button = self.window.cover.continue_number
        drive = self.audio_drive
        self.window.model.number_offset = 0
        button.setEnabled(False)
        button.setToolTip("Load another disc to continue its track numbering.")
        if drive is None or not self.disc.tracks or self.workspaces.closed:
            self.window.model.refresh()
            return

        offset = self.disc.first_track - drive.layout.tracks[0].number
        self.window.model.number_offset = offset
        self.window.model.refresh()
        history = self.workspaces.current.numbering
        history.remember(
            drive.layout.toc_hash,
            max(track.number for track in self.disc.tracks) + offset,
        )
        number = history.next_number
        if history.error:
            button.setToolTip(history.error)
        elif number is not None:
            button.setToolTip(f"Start this disc at track {number}.")
            button.setEnabled(not self.workspaces.busy and not self.window.closing)
        elif history.previous is not None:
            button.setToolTip("The previous disc's number exceeds the numbering limit.")

    def continue_track_numbering(self) -> None:
        if (
            self.window.closing
            or self.workspaces.busy
            or self.audio_drive is None
            or not self.disc.tracks
        ):
            return
        number = self.workspaces.current.numbering.next_number
        if number is not None:
            self.window.cover.first_track.setValue(number)

    def check_all(self) -> None:
        checked = self.window.check_all.checkState() != Qt.CheckState.Unchecked
        self.window.model.check_all(checked)

    def selection_changed(self) -> None:
        self.hidden_audio.refresh()
        total = len(self.disc.tracks)
        count = sum(track.checked for track in self.disc.tracks)
        if not count:
            state = Qt.CheckState.Unchecked
        elif count == total:
            state = Qt.CheckState.Checked
        else:
            state = Qt.CheckState.PartiallyChecked

        self.window.check_all.setCheckState(state)
        frames = sum(
            track.display_length_frames for track in self.disc.tracks if track.checked
        )
        self.window.profiles.status.setText(
            f"{count} / {total} tracks · {format_frames(frames)}"
            if total
            else "No audio CD in drive"
        )

    def transport(self, command: str) -> None:
        if command == "eject":
            self.media.tray()
        elif command == "disc":
            self.execute("cd_information")
        elif command == "metadata":
            self.execute("get_metadata")
        elif command == "submit":
            self.execute("submit_metadata")
        else:
            self.playback.command(command)

    def _extract(self, command: str = "copy_wav") -> None:
        if self.playback.handoff(lambda: self._extract(command)):
            return
        if self.window.closing or self.workspaces.busy:
            return
        drive, disc = self.audio_drive, self.disc
        if drive is not None:
            if command not in (
                "copy_wav",
                "catalog_wav",
                "catalog_compressed",
                "indices_wav",
                "indices_compressed",
                "image_wav",
                "copy_compressed",
                "image_compressed",
                "test_tracks",
                "test_copy_wav",
                "test_copy_compressed",
                "test_image_wav",
                "test_image_compressed",
            ):
                # Every extraction command is one of these.
                return

            catalog = command.startswith("catalog_")
            indices = command.startswith("indices_")
            image = command.startswith(("image_", "test_image_"))
            operation = ExtractionOperation.COPY
            if command == "test_tracks":
                operation = ExtractionOperation.TEST
            elif command.startswith(("test_copy_", "test_image_")):
                operation = ExtractionOperation.TEST_COPY

            if operation == ExtractionOperation.TEST and not any(
                track.checked for track in self.disc.tracks
            ):
                self.window.model.check_all(True)
            if not image and not any(track.checked for track in self.disc.tracks):
                self._message(
                    "No tracks selected", "Check at least one track to extract."
                )
                return

            include_indices = (
                indices
                or image
                or (
                    operation.writes_audio
                    and not catalog
                    and bool(self.settings.get("tools/create_cue"))
                )
            )
            mode = OutputMode.TRACKS
            if indices:
                mode = OutputMode.INDICES
            elif catalog:
                mode = OutputMode.CATALOG
            selected_tracks = None
            if not image:
                selected_tracks = tuple(
                    track.number for track in self.disc.tracks if track.checked
                )
            try:
                if not self.prepare_secure_read(lambda: self._extract(command)):
                    return
                reading = self.reading(drive)
                requirements = ExtractionLayoutRequirements(
                    gap_policy=GapPolicy.NEXT
                    if image or indices
                    else self.gap_handling.policy,
                    selected_tracks=selected_tracks,
                    include_indices=include_indices,
                    correction=reading.correction,
                    output_mode=OutputMode.IMAGE if image else mode,
                    catalog=catalog_settings(self.settings.snapshot)
                    if catalog
                    else None,
                )
                unresolved = requirements.unresolved(drive.layout)
            except (ValueError, OSError) as error:
                self._message("Cannot plan extraction", str(error))
                return

            if unresolved:
                self._detect_gaps(
                    include_indices=include_indices,
                    extraction=requirements,
                    on_complete=lambda: self._extract(command),
                )
                return

            if operation == ExtractionOperation.TEST:
                directory = self.persistence.library_location().parent / "test-results"
                try:
                    directory.mkdir(parents=True, exist_ok=True)
                except OSError as error:
                    self._message("Cannot save test results", str(error))
                    return
            else:
                directory = self._choose_output_directory()

            if self.audio_drive is not drive or self.disc is not disc:
                self.window.profiles.notice.setText(
                    "Extraction not started: the CD changed while choosing the folder."
                )
                return
            if directory is not None and not self.window.closing:
                try:
                    self.start_extraction(
                        directory,
                        image=image,
                        output_mode=mode,
                        operation=operation,
                        compressed=command.endswith("_compressed"),
                    )
                except ExtractionNotStarted:
                    self.window.profiles.notice.setText(NOT_STARTED)
                except ValueError as error:
                    self._message("Cannot plan extraction", str(error))
                else:
                    if operation.writes_audio:
                        self._last_output_directory = directory

            return

        self._message("Extraction", "Load an audio CD or virtual disc first.")

    def _choose_output_directory(self) -> Path | None:
        directory = preference_directory(self.settings, "directories/path")
        specified = self.settings.get("directories/mode") == "specified"
        if specified and directory.is_dir():
            return directory

        if (
            not specified
            and self._last_output_directory is not None
            and self._last_output_directory.is_dir()
        ):
            directory = self._last_output_directory

        selected = QFileDialog.getExistingDirectory(
            self.window, "Choose WAV output folder", str(directory)
        )
        return Path(selected) if selected else None

    def _copy_range(self, *, compressed: bool = False) -> None:
        show_range(self, compressed=compressed)

    def _gap_defaults(self) -> GapSettings:
        return GapSettings(
            GapMethod(str(self.settings.get("drive/gaps/method"))),
            GapAccuracy(str(self.settings.get("drive/gaps/accuracy"))),
        )

    def _gap_store(self) -> GapSettingsStore:
        assert self.settings.path is not None
        root = (
            self.virtual_workspace.library_path.parent
            if self.virtual_workspace
            else self.settings.path.parent
        )
        return GapSettingsStore(root / "drive-gaps")

    def _test_gaps(self, *, discover: bool = True) -> None:
        if self.playback.handoff(lambda: self._test_gaps(discover=discover)):
            return
        if self.window.closing or self.workspaces.busy or not self.disc.tracks:
            return
        if (
            isinstance(self.window.active_dialog, TaskDialog)
            and self.window.active_dialog.busy
        ):
            return
        drive = self.audio_drive
        if drive is None:
            self._message(
                "Test Gaps On Silence", "Load an audio CD or virtual source first."
            )
            return
        if discover and unresolved_audio_layout(drive.layout, include_indices=False):
            self._detect_gaps(
                on_complete=lambda: self._test_gaps(discover=False),
                allow_partial=True,
            )
            return

        try:
            settings = self.reading(drive)
        except (OSError, ValueError) as error:
            self._message("Test Gaps On Silence", str(error))
            return

        disc, layout = self.disc, drive.layout
        dialog = GapSilenceDialog(
            drive,
            settings,
            self.playback.service,
            is_current=lambda: (
                not self.window.closing
                and not self.workspaces.busy
                and self.audio_drive is drive
                and self.disc is disc
                and drive.layout == layout
            ),
            parent=self.window,
        )
        dialog.runner.completed.connect(self.playback.refresh)
        dialog.analyzed.connect(
            lambda analysis: self.hidden_audio.remember(disc, analysis)
        )
        self.window.show_dialog(dialog, media_id=drive.layout.media_id)

        def start() -> None:
            dialog.start()
            self.playback.refresh()

        QTimer.singleShot(0, start)

    def _detect_gaps(
        self,
        *,
        include_indices: bool = False,
        gap_policy: GapPolicy | None = None,
        selected_tracks: tuple[int, ...] | None = None,
        extraction: ExtractionLayoutRequirements | None = None,
        on_complete: Callable[[], None] | None = None,
        allow_partial: bool = False,
    ) -> None:
        if self.playback.handoff(
            lambda: self._detect_gaps(
                include_indices=include_indices,
                gap_policy=gap_policy,
                selected_tracks=selected_tracks,
                extraction=extraction,
                on_complete=on_complete,
                allow_partial=allow_partial,
            )
        ):
            return
        if self.window.closing or self.workspaces.busy or not self.disc.tracks:
            return
        drive = self.audio_drive
        if drive is None:
            self._message(
                "Detect Gaps",
                "Load an audio CD or virtual source to inspect its gaps and indices.",
            )
            return

        if on_complete is None and not include_indices and drive.layout.gaps_known:
            self._refresh_gaps(drive.layout)
            self.window.profiles.notice.setText("Disc gaps available")
            return

        original_layout, original_disc = drive.layout, self.disc
        dialog = LayoutDiscoveryDialog(
            drive,
            self.window,
            include_indices=include_indices,
            settings=self._gap_defaults(),
            store=self._gap_store(),
        )

        def finished(_code: int) -> None:
            if self.window.closing:
                return
            if (
                self.workspaces.busy
                or self.audio_drive is not drive
                or self.disc is not original_disc
                or drive.layout != original_layout
            ):
                self.window.profiles.notice.setText(
                    "Layout results discarded: the loaded source changed."
                )
                return

            result = dialog.discovery
            if result is None:
                self.window.profiles.notice.setText(
                    f"Gap detection failed: {dialog.error}"
                    if dialog.error
                    else "Gap detection cancelled"
                )
                return

            if isinstance(drive, HardwareDrive):
                self.audio_drive = drive.with_layout(result.layout)
            elif result.layout != original_layout:
                self.window.profiles.notice.setText(
                    "Layout results discarded: the virtual source changed."
                )
                return

            self._refresh_gaps(result.layout)
            if on_complete is None:
                unresolved = tuple(
                    track.number
                    for track in result.layout.tracks
                    if not track.pregap_known
                )
            else:
                unresolved = unresolved_audio_layout(
                    result.layout, include_indices=include_indices
                )
            if unresolved:
                numbers = ", ".join(f"{number:02d}" for number in unresolved)
                self.window.profiles.notice.setText(
                    f"Detection incomplete for tracks {numbers}; "
                    "unresolved gaps or indices remain unknown"
                )
            else:
                self.window.profiles.notice.setText(
                    "Disc gaps and indices available"
                    if include_indices
                    else "Disc gaps available"
                )
            if on_complete is not None:
                # Report partial discovery honestly, but resume when it has
                # resolved every boundary needed by the requesting operation.
                if extraction is not None:
                    try:
                        required = extraction.unresolved(result.layout)
                    except ValueError as error:
                        self._message("Cannot plan extraction", str(error))
                        return
                else:
                    required = unresolved_audio_layout(
                        result.layout,
                        include_indices=include_indices,
                        gap_policy=gap_policy,
                        selected_tracks=selected_tracks,
                    )
                if (
                    required
                    and not allow_partial
                    and not self._assume_no_gaps(result.layout, required)
                ):
                    return

                applied_drive = self.audio_drive

                def continue_if_current() -> None:
                    if (
                        self.audio_drive is applied_drive
                        and self.disc is original_disc
                        and not self.workspaces.busy
                        and not self.window.closing
                    ):
                        on_complete()

                QTimer.singleShot(0, continue_if_current)

        dialog.finished.connect(finished)
        self.window.show_dialog(dialog, media_id=drive.layout.media_id)
        QTimer.singleShot(0, dialog.start)

    def _assume_no_gaps(self, layout: DiscLayout, required: tuple[int, ...]) -> bool:
        """Go on without the gaps detection left open; False when that is unsafe.

        A data track's pregap stays unknown. The audio before it then ends at
        the assumed data boundary.
        """
        drive = self.audio_drive
        if not isinstance(drive, HardwareDrive):
            return False

        assumed = without_undetermined_gaps(layout, required)
        still_open = {
            track.number
            for track in assumed.tracks
            if track.number in required
            and not (track.pregap_known and track.indices_complete)
            and not track.data_boundary_assumed
        }
        if still_open:
            return False

        self.audio_drive = drive.with_layout(assumed)
        self._refresh_gaps(assumed)
        self.window.profiles.notice.setText(assumption_notice(assumed, required))
        return True

    def _refresh_gaps(self, layout: DiscLayout) -> None:
        by_number = {track.number: track for track in layout.tracks}
        policy = self.gap_handling.policy
        for track in self.disc.tracks:
            source = by_number[track.number]
            track.gap_frames = (
                source.start - source.pregap_start if source.pregap_known else None
            )
            try:
                track.output_range = track_audio_ranges(layout, source, policy).output
            except ValueError:
                # Until the required boundaries are known, retain the TOC display.
                # Planning still rejects an extraction with unresolved ownership.
                track.output_range = None
        self.window.model.refresh()
        self.selection_changed()

    def _cd_information(self) -> None:
        self.insertion.dismiss()
        disc = self.disc
        source = CDInformation(
            title=self.disc.title,
            artist=self.disc.artist,
            year=self.disc.year,
            genre=self.disc.genre,
            first_track=self.disc.first_track,
            category=self.disc.category,
            various_artists=self.disc.various_artists,
            upc=self.disc.upc,
            extended=self.disc.extended,
        )
        dialog = CDInformationDialog(source, self.window)

        def commit(result: int) -> None:
            if result != QDialog.DialogCode.Accepted or self.disc is not disc:
                return

            info = dialog.information
            for field in dialog.edited_fields:
                key = "track_number_start" if field == "first_track" else field
                self.disc.metadata_defaults.pop(key, None)
            self.disc.title, self.disc.artist = info.title, info.artist
            self.disc.year, self.disc.genre = info.year, info.genre
            self.disc.first_track = info.first_track
            self.disc.category, self.disc.various_artists = (
                info.category,
                info.various_artists,
            )
            self.disc.upc, self.disc.extended = info.upc, info.extended
            self.window.metadata.set_disc(self.disc)
            self.window.cover.first_track.setValue(info.first_track)

        dialog.finished.connect(commit)
        self.window.show_dialog(
            dialog,
            media_id=self.audio_drive.layout.media_id if self.audio_drive else None,
        )

    def _extended_information(self) -> None:
        """EAC's track chooser, with the highlighted track preselected."""
        tracks = self.window.model.tracks
        if not tracks:
            return
        index = self.window.table.currentIndex()
        chooser = TrackChooserDialog(
            tracks, index.row() if index.isValid() else 0, self.window
        )

        def edit(row: int) -> None:
            track = tracks[row]
            dialog = ExtendedInformationDialog(track.title, track.extended, chooser)

            def commit(result: int) -> None:
                if result == QDialog.DialogCode.Accepted:
                    track.extended = dialog.text
                    chooser.refresh()

            dialog.finished.connect(commit)
            dialog.open()

        chooser.extended_requested.connect(edit)
        self.window.show_dialog(
            chooser,
            media_id=self.audio_drive.layout.media_id if self.audio_drive else None,
        )

    def _estimated_preset(self) -> OutputPreset | None:
        """The first output preset Copy Compressed writes, for Compr. Size."""
        return next((p for p in self.settings.output_presets if p.enabled), None)

    def _edit_lyrics(self, row: int) -> None:
        if not 0 <= row < len(self.window.model.tracks):
            return
        track = self.window.model.tracks[row]
        dialog = LyricsDialog(tag_text(track.tags, "LYRICS"), self.window)

        def save() -> None:
            # The dialog is modal over this disc, but its track may be gone.
            if not any(item is track for item in self.window.model.tracks):
                return
            track.tags = edit_tag_fields(track.tags, {"LYRICS": dialog.lyrics()})
            self.window.model.refresh()

        dialog.accepted.connect(save)
        self.window.show_dialog(dialog)

    def _get_lyrics(self) -> None:
        """EAC's Get Lyrics: every track in turn, searched on LRCLIB."""
        if self.window.closing or self.workspaces.busy:
            return
        drive = self.audio_drive
        if drive is None or not self.disc.tracks:
            self._message("Get Lyrics", "Load an audio source first.")
            return
        try:
            search = LrclibSearch(
                self.resources, str(self.settings.get("metadata/lyrics/server"))
            )
        except ValueError as error:
            self._message("Get Lyrics", str(error))
            return

        offline = bool(self.settings.get("metadata/provider/offline"))
        dialog = LyricsSearchDialog(
            sorted(self.disc.tracks, key=lambda track: track.number),
            search,
            FetchMode.OFFLINE if offline else FetchMode.ONLINE,
            self.window,
            album_artist=self.disc.artist,
        )
        dialog.finished.connect(lambda _result: self.window.model.refresh())
        self.window.show_dialog(dialog, media_id=drive.layout.media_id)

    def _shuffle(self) -> None:
        tracks = list(self.window.model.tracks)
        random.shuffle(tracks)
        self.window.model.reorder(tracks)

    def _clear_metadata(self) -> None:
        """EAC's Clear Actual CD Information, confirmed with a base name."""
        disc = self.disc
        dialog = ClearInformationDialog(
            str(self.settings.get("metadata/clear_base_name")), self.window
        )

        def commit(result: int) -> None:
            if result != QDialog.DialogCode.Accepted or self.disc is not disc:
                return
            base_name = dialog.base_name.text().strip()
            before = deepcopy(disc)
            clear_disc_information(disc, base_name)
            self._cleared = (disc, before)
            self._refresh_undo()
            try:
                self.settings.update({"metadata/clear_base_name": base_name})
            except (OSError, ValueError) as error:
                self._message("Clear", str(error))
            self.window.metadata.set_disc(disc)
            # The cover panel holds the front cover that would be saved.
            self.window.cover.set_disc(disc)
            self.window.model.refresh()

        dialog.finished.connect(commit)
        self.window.show_dialog(
            dialog,
            media_id=self.audio_drive.layout.media_id if self.audio_drive else None,
        )

    def _undo_clear(self) -> None:
        """Bring back what Clear Actual CD Information removed; the library
        entry follows, as for any change."""
        if self._cleared is None or self._cleared[0] is not self.disc:
            return
        disc, before = self._cleared
        restore_disc_information(disc, before)
        self._cleared = None
        self.window.metadata.set_disc(disc)
        self.window.cover.set_disc(disc)
        front = next((a for a in disc.artwork if a.role == "front"), None)
        if front is not None:
            self.window.cover.set_cover(front.data)
        self.window.model.refresh()
        self._refresh_undo()

    def _refresh_undo(self) -> None:
        menus = getattr(self.window, "menus", None)
        action = menus.actions.get("undo_clear") if menus is not None else None
        if action is not None:
            action.setEnabled(
                self._cleared is not None and self._cleared[0] is self.disc
            )

    def _open_link(self, url: str) -> None:
        if not QDesktopServices.openUrl(QUrl(url)):
            self._message("Internet Links", f"Could not open {url}.")

    def _transform_metadata(self, command: str) -> None:
        for track in self.disc.tracks:
            if command == "swap_artist":
                track.artist, track.title = track.title, track.artist
            elif command == "split_artist":
                artist, separator, title = track.title.partition(" - ")

                if separator:
                    track.artist, track.title = artist.strip(), title.strip()
            else:
                for field in ("title", "artist", "composer"):
                    value = getattr(track, field)
                    if command == "title_case":
                        value = value.title()
                    elif command == "lower_case":
                        value = value.lower()
                    else:
                        value = " ".join(value.split())

                    setattr(track, field, value)

        self.window.model.refresh()

    def _copy_metadata(self) -> None:
        text = "\n".join(f"{t.artist} / {t.title}" for t in self.disc.tracks)
        QApplication.clipboard().setText(text)

    def _paste_metadata(self) -> None:
        lines = QApplication.clipboard().text().splitlines()
        if len(lines) != len(self.disc.tracks):
            self._message(
                "Clipboard",
                "Paste one line per track. No track information was changed.",
            )
            return

        for track, line in zip(self.disc.tracks, lines, strict=True):
            artist, separator, title = line.partition(" / ")
            track.title = (title if separator else line)[:127]

            if separator:
                track.artist = artist[:127]

        self.window.model.refresh()

    def _refresh_profiles(self, selected: str = "Default") -> None:
        names = self.profiles.names()
        selector = self.window.profiles.selector
        selector.clear()
        selector.addItems(["Default (Complete)", *sorted(names)])
        index = selector.findText(selected)
        selector.setCurrentIndex(max(0, index))

    def _new_profile(self) -> None:
        name, accepted = QInputDialog.getText(
            self.window,
            "Create New Profile",
            "Please enter the name of the profile to be created.",
        )

        if accepted and name.strip():
            name = name.strip()
            if "/" in name or "\\" in name or name == "Default (Complete)":
                self._message(
                    "Profile name",
                    "Use a name without slashes or the reserved default name.",
                )
                return

            self._store_profile(name)

    def _drive_records(self) -> DriveRecords:
        return DriveRecords(
            settings=self.drive_settings,
            offsets=self.drive_offsets,
            gaps=self._gap_store(),
            capabilities=self.drive_capabilities,
        )

    def _profile_drives(self) -> tuple[DrivePreset, ...]:
        """The drive presets to save: the selected drive's current values
        replace its earlier preset, and other drives' presets are kept."""
        drives = self.settings.drives
        identity = self.drive_identity
        if identity is None:
            return drives

        drive = self.audio_drive
        name = drive.info.name if drive is not None else identity.model
        preset = drive_preset(
            name, identity, self.settings.snapshot, self._drive_records()
        )
        others = tuple(item for item in drives if item.device_id != preset.device_id)
        return (*others, preset)

    def _apply_drive_presets(self) -> None:
        """Give each drive in the loaded profile its saved Drive Options."""
        records = self._drive_records()
        files = [
            prepared
            for preset in self.settings.drives
            for prepared in preset_files(preset, records)
        ]
        if files:
            save_group(tuple(files))
            self._apply_saved_read_features()

    def _store_profile(self, name: str) -> None:
        try:
            self.profiles.save(name, self._profile_drives())
        except (ValueError, OSError) as error:
            self._message("Profile", str(error))
            return

        self._refresh_profiles(name)

    def _save_profile(self) -> None:
        name = self.window.profiles.selector.currentText()

        if name == "Default (Complete)":
            self._new_profile()
        else:
            self._store_profile(name)

    def _load_profile(self) -> None:
        name = self.window.profiles.selector.currentText()

        try:
            self.profiles.load(None if name == "Default (Complete)" else name)
            self._apply_drive_presets()
        except (ValueError, OSError) as error:
            self._message("Profile", str(error))
        else:
            apply_preferences(self.settings)
            self.playback.apply_preferences()
            self.refresh_metadata_provider()
            self.window.model.refresh()

    def _delete_profile(self) -> None:
        name = self.window.profiles.selector.currentText()
        if name == "Default (Complete)":
            return

        if (
            QMessageBox.question(
                self.window, "Delete Profile", f'Delete profile "{name}"?'
            )
            == QMessageBox.StandardButton.Yes
        ):
            try:
                self.profiles.delete(name)
            except (ValueError, OSError) as error:
                self._message("Profile", str(error))
                return

            self._refresh_profiles()

    def _message(self, title: str, text: str) -> None:
        box = QMessageBox(
            QMessageBox.Icon.Information,
            title,
            text,
            QMessageBox.StandardButton.Ok,
            self.window,
        )
        self.window.show_dialog(box)

    def unavailable(self, command: str) -> None:
        action = self.window.menus.actions.get(command)
        title = action.text().replace("&", "").rstrip(".") if action else "Playback"
        self._message(
            title,
            "This operation needs the audio core or a provider, which will be added "
            "later. No disc, audio file, or network service has been accessed.",
        )

    def _about(self) -> None:
        self.window.show_dialog(AboutDialog(self.window))

    def _help(self) -> None:
        """Open the website's page for the window in use."""
        window = QApplication.activeWindow() or self.window
        if not open_help(window):
            self._message("OpenAudioCopy Help", f"Could not open {help_url(window)}.")
