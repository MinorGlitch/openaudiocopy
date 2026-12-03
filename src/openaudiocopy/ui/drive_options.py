"""The loaded drive's records for Drive Options, gathered from its stores."""

from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from openaudiocopy.core.layout.settings import GapSettings
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.detection.model import DriveRecord, Outcome
from openaudiocopy.devices.hardware.detection.strategy import (
    chosen_options,
    select_strategy,
)
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.gap_settings import GapRecord
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.devices.writing.offsets import WriterOffset
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.ui.settings.drive_sheet import DriveSheet

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController

type Prepared = tuple[Path, bytes]


def drive_sheet(controller: WindowController) -> DriveSheet:
    """Drive Options for the loaded drive, or the general values without one."""
    from openaudiocopy.ui.workflows.copy_disc import show_writer_calibration
    from openaudiocopy.ui.workflows.recorders import (
        show_recorder_features,
        writer_offsets,
    )

    drive = controller.audio_drive
    if not isinstance(drive, HardwareDrive) or drive.identity is None:
        return DriveSheet()
    identity = drive.identity
    declared = drive.declared_features
    workspace = controller.virtual_workspace

    gap_store = controller._gap_store()
    gap_record = gap_store.load(identity)
    writer_store = writer_offsets(controller)
    writer_record = writer_store.load(identity)
    read_offset = controller.drive_offsets.load(identity)
    detection = controller._detected_features()

    def prepare_values(values: Mapping[str, SettingValue]) -> Prepared:
        return controller.drive_settings.prepare(identity, values)

    def features(record: DriveRecord) -> SecureSettings:
        return select_strategy(record, declared=declared).secure

    def returns_c2(record: DriveRecord) -> bool:
        return record.detection.c2_support.outcome == Outcome.YES or (
            declared is not None and declared.use_c2
        )

    def prepare_detection(
        record: DriveRecord, accurate_stream: bool, caches_audio: bool, use_c2: bool
    ) -> Prepared:
        options = chosen_options(
            record,
            accurate_stream=accurate_stream,
            caches_audio=caches_audio,
            use_c2=use_c2,
            declared=declared,
        )
        return controller.drive_capabilities.prepare(replace(record, options=options))

    def detect_read_features(apply: Callable[[DriveRecord], None]) -> None:
        controller.show_drive_features(stage=apply)

    def prepare_read_offset(frames: int) -> Prepared:
        # A typed offset becomes this drive's own, as in EAC.
        record = DriveOffset(
            identity=identity, frames=frames, origin=OffsetOrigin.MANUAL
        )
        return controller.drive_offsets.prepare(record)

    def prepare_gaps(settings: GapSettings) -> Prepared:
        preferred = gap_record.preferred if gap_record else None
        return gap_store.prepare(identity, GapRecord(settings, preferred))

    def prepare_writer(frames: int) -> Prepared:
        return writer_store.prepare(WriterOffset(identity=identity, frames=frames))

    def calibrate_writer(saved: Callable[[int], None]) -> None:
        def offset_saved(writer: HardwareIdentity, frames: int) -> None:
            if writer == identity:
                saved(frames)

        show_writer_calibration(controller, saved=offset_saved)

    # The recorder that is this drive; in the virtual workspace the virtual
    # recorder stands for the loaded virtual drive.
    recorder = (
        workspace.writer.recorder.identifier
        if workspace is not None
        else drive.info.identifier
    )

    def detect_write_features(
        detected: Callable[[bool | None, bool | None], None],
    ) -> None:
        show_recorder_features(
            controller, modal=True, recorder=recorder, detected=detected
        )

    return DriveSheet(
        values=controller.drive_settings.load(identity),
        prepare_values=prepare_values,
        detect_read_features=detect_read_features,
        detection=detection,
        features=features,
        returns_c2=returns_c2,
        prepare_detection=prepare_detection,
        selectable_speeds=(
            detection.detection.selectable_speeds.rates
            if detection is not None and detection.detection.selectable_speeds
            else None
        ),
        configure_offset=controller.show_drive_offset,
        read_offset=(
            read_offset.frames
            if read_offset is not None and read_offset.frames is not None
            else 0
        ),
        prepare_read_offset=prepare_read_offset,
        gap_settings=(
            gap_record.settings
            if gap_record is not None
            else controller._gap_defaults()
        ),
        prepare_gap_settings=prepare_gaps,
        writer_offset=writer_record.frames if writer_record else None,
        prepare_writer_offset=prepare_writer,
        calibrate_writer=calibrate_writer,
        detect_write_features=detect_write_features,
    )
