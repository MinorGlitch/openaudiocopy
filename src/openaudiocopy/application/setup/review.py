"""Describe the proposed settings for review, without guessing what is unknown."""

from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.naming import NamingMetadata
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.planning.filenames import named_track
from openaudiocopy.core.planning.naming import album_values, folder_parts
from openaudiocopy.devices.hardware.detection.model import (
    DriveRecord,
    Finding,
    Outcome,
)
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.encoding.adapter import adapter_for
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.metadata.providers import provider_info
from openaudiocopy.preferences import Profile
from openaudiocopy.preferences.naming import naming_settings

from .service import SetupDrive

READING_MODES = {
    "secure": "Secure",
    "paranoid": "Paranoid",
    "fast": "Fast",
    "burst": "Burst",
}
OUTCOMES = {Outcome.YES: "Yes", Outcome.NO: "No", Outcome.INCONCLUSIVE: "Unknown"}
OFFSET_SOURCES = {
    OffsetOrigin.PUBLISHED: "from the AccurateRip database",
    OffsetOrigin.CALIBRATED: "measured from key discs",
    OffsetOrigin.MANUAL: "entered by you",
    OffsetOrigin.TEST_CD: "from the offset test CD",
    OffsetOrigin.DETECTED: "detected from one CD",
}

Row = tuple[str, str]


@dataclass(frozen=True, slots=True)
class ReviewSection:
    title: str
    rows: tuple[Row, ...]


def drive_title(drive: SetupDrive) -> str:
    """The drive's name in OpenAudioCopy beside its model, or the model alone."""
    model = drive.listing.info.name.strip()
    if drive.name:
        return f"{drive.name} ({model})"
    return model


def feature_rows(record: DriveRecord | None) -> tuple[Row, ...]:
    """The drive's read features as EAC's wizard lists them."""
    if record is None:
        return (
            ("Accurate stream:", "Not detected"),
            ("Audio cache:", "Not detected"),
            ("C2 error information:", "Not detected"),
        )

    detection, options = record.detection, record.options
    c2 = OUTCOMES[detection.c2_support.outcome]
    if detection.c2_support.outcome is Outcome.YES:
        # Detection shows only that the drive returns C2 pointers; using them
        # is the user's choice, as in EAC.
        c2 += ", used" if options.use_c2 else ", not used"
    return (
        (
            "Accurate stream:",
            _feature(detection.accurate_stream, options.accurate_stream),
        ),
        ("Audio cache:", _feature(detection.cache.caching, options.caches_audio)),
        ("C2 error information:", c2),
    )


def offset_text(offset: DriveOffset | None) -> str:
    """The drive's read sample offset correction and where it came from."""
    if offset is None or offset.frames is None:
        return "Not set"
    source = OFFSET_SOURCES.get(offset.origin)
    value = f"{offset.frames:+d} samples"
    return f"{value}, {source}" if source else value


def review(
    profile: Profile, drives: tuple[SetupDrive, ...], cancel: CancellationToken
) -> tuple[ReviewSection, ...]:
    settings = profile.settings
    mode = str(settings.get("drive/extraction/mode"))
    sections = [
        ReviewSection("Reading", (("Reading mode:", READING_MODES.get(mode, mode)),))
    ]

    for drive in drives:
        rows: list[Row] = []
        if drive.identity is not None:
            rows.append(("Firmware:", drive.identity.firmware))
        rows.extend(feature_rows(drive.features))
        rows.append(("Read offset:", offset_text(drive.offset)))
        sections.append(ReviewSection(drive_title(drive), tuple(rows)))
    if not drives:
        sections.append(ReviewSection("Drives", (("Drives:", "Set up later"),)))

    sections.append(ReviewSection("Outputs", _output_rows(profile, cancel)))
    sections.append(ReviewSection("Metadata", _metadata_rows(profile)))
    sections.append(ReviewSection("Files", _file_rows(profile)))
    cancel.check()
    return tuple(sections)


def _feature(finding: Finding, choice: bool | None) -> str:
    if choice is None:
        return OUTCOMES[finding.outcome]
    return ("Yes" if choice else "No") + " (set by you)"


def _output_rows(profile: Profile, cancel: CancellationToken) -> tuple[Row, ...]:
    rows = []
    for preset in profile.outputs:
        cancel.check()
        if not preset.enabled:
            rows.append((f"{preset.name}:", "Off"))
            continue
        try:
            identity = adapter_for(preset).resolve(preset, cancel)
            rows.append((f"{preset.name}:", identity.version))
        except (OSError, ValueError, EncoderError) as error:
            rows.append((f"{preset.name}:", f"Needs attention: {error}"))
    return tuple(rows)


def _metadata_rows(profile: Profile) -> tuple[Row, ...]:
    settings = profile.settings
    provider = str(settings.get("metadata/provider/name"))
    rows = [("Provider:", provider_info(provider).name)]
    if provider == "musicbrainz" and not settings.get("metadata/musicbrainz/contact"):
        rows.append(("Contact:", "Not set; add it before searching online"))
    return tuple(rows)


def _file_rows(profile: Profile) -> tuple[Row, ...]:
    settings = profile.settings
    naming = naming_settings(settings)
    values = album_values(
        AlbumMetadata(title="Album", performer="Artist"), NamingMetadata(), 12
    )
    filename = named_track(
        number=3,
        title="Northern Lights",
        performer="Artist",
        composer="Composer",
        frames=44100 * 240,
        values=values,
        naming=naming,
    )
    # The example takes the first output's extension in place of WAV's.
    output = next((preset for preset in profile.outputs if preset.enabled), None)
    if output is not None:
        filename = filename.removesuffix(".wav") + output.extension

    destination = str(settings.get("directories/path") or "") or "Music folder"
    if settings.get("directories/mode") == "ask":
        destination = "Ask before each extraction"
    return (
        ("Example:", "/".join((*folder_parts(naming, values), filename))),
        ("Destination:", destination),
    )
