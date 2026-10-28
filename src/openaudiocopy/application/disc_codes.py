"""Enrich a frozen output plan with optional disc identifiers before reading audio."""

from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, DeviceError, DeviceErrorCode
from openaudiocopy.core.disc_metadata.identifiers import valid_catalog, valid_isrc
from openaudiocopy.core.models.tags import TagValues
from openaudiocopy.core.planning.plan import ExtractionPlan

from .disc_metadata import DiscMetadata, MetadataStatus, read_disc_metadata


@dataclass(frozen=True, slots=True)
class CodePreparation:
    plan: ExtractionPlan
    notices: tuple[str, ...] = ()
    metadata: DiscMetadata | None = None


def _fill_identifier(
    tags: TagValues,
    name: str,
    value: str | None,
    label: str,
) -> tuple[TagValues, tuple[str, ...]]:
    if value is None:
        return tags, ()
    valid = valid_catalog(value) if name == "BARCODE" else valid_isrc(value)
    if not valid:
        return tags, (f"{label}: invalid disc identifier was not applied.",)
    if name == "ISRC":
        value = value.upper()

    existing = tuple(text for key, text in tags if key == name)
    if existing:
        if any(text.upper() != value for text in existing):
            return tags, (
                f"{label}: the disc differs from the existing value; "
                "the existing value was retained.",
            )
        return tags, ()
    return (*tags, (name, value)), ()


def prepare_disc_codes(
    plan: ExtractionPlan,
    drive: AudioDrive,
    cancel: CancellationToken,
) -> CodePreparation:
    cancel.check()
    if not plan.cue_metadata.read_codes or not plan.output.cue_sheets:
        return CodePreparation(plan)
    if plan.layout != drive.layout or plan.drive.identifier != drive.info.identifier:
        raise DeviceError(
            DeviceErrorCode.MEDIA_CHANGED,
            "The disc changed before its identifiers could be read",
        )

    result = read_disc_metadata(
        drive,
        cancel,
        text=False,
        codes=True,
        track_numbers=tuple(track.source.number for track in plan.tracks),
    )
    notices = [
        f"{label}: {item.status.value}."
        for label, item in (
            ("Disc catalog number", result.catalog),
            *((f"Track {number:02d} ISRC", item) for number, item in result.isrcs),
        )
        if item.status
        not in (MetadataStatus.READ, MetadataStatus.ABSENT, MetadataStatus.SKIPPED)
    ]
    catalog = (
        result.catalog.value if result.catalog.status == MetadataStatus.READ else None
    )
    tags, warnings = _fill_identifier(
        plan.tags.values, "BARCODE", catalog, "Disc catalog number"
    )
    notices.extend(warnings)
    codes = {
        number: item.value
        for number, item in result.isrcs
        if item.status == MetadataStatus.READ
    }
    tracks = []
    for track in plan.tracks:
        values, warnings = _fill_identifier(
            track.tags,
            "ISRC",
            codes.get(track.source.number),
            f"Track {track.source.number:02d} ISRC",
        )
        notices.extend(warnings)
        tracks.append(replace(track, tags=values))
    cancel.check()
    prepared = replace(plan, tags=replace(plan.tags, values=tags), tracks=tuple(tracks))
    return CodePreparation(prepared, tuple(notices), result)
