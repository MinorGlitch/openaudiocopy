"""Validate proposed settings and describe unfinished setup without guessing."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.naming import NamingMetadata, NamingSettings
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.planning.filenames import named_track
from openaudiocopy.core.planning.naming import album_values, folder_parts
from openaudiocopy.encoding.adapter import adapter_for
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.preferences import Profile

from .service import SetupDrive


def review(
    profile: Profile, drives: tuple[SetupDrive, ...], cancel: CancellationToken
) -> str:
    settings = profile.settings
    naming = NamingSettings(
        track=str(settings.get("naming/scheme")),
        folder=str(settings.get("naming/folder")),
        replace_spaces=bool(settings.get("naming/replace_spaces")),
    )
    values = album_values(
        AlbumMetadata(title="Album", performer="Artist"), NamingMetadata(), 12
    )
    folders = folder_parts(naming, values)
    filename = named_track(
        number=3,
        title="Northern Lights",
        performer="Artist",
        composer="Composer",
        frames=44100 * 240,
        values=values,
        naming=naming,
    )
    mode = settings.get("drive/extraction/mode")
    lines = [f"Reading mode: {mode}"]
    for drive in drives:
        lines.append(
            f"\n{drive.name or drive.listing.info.name} "
            f"— {drive.listing.info.identifier}"
        )
        lines.append(
            "Read tests: " + ("available" if drive.features else "not yet run")
        )
        lines.append(
            "Offset: "
            + (drive.offset.description if drive.offset else "not configured")
        )
    if not drives:
        lines.append("Drives: configure later")
    lines.append("\nOutputs:")
    for preset in profile.outputs:
        cancel.check()
        if not preset.enabled:
            lines.append(f"{preset.name}: disabled")
            continue
        try:
            identity = adapter_for(preset).resolve(preset, cancel)
            lines.append(f"{preset.name}: {identity.version}")
        except (OSError, ValueError, EncoderError) as error:
            lines.append(f"{preset.name}: needs attention — {error}")
    lines.append(f"\nMetadata: {settings.get('metadata/provider/name')}")
    if settings.get("metadata/provider/name") == "musicbrainz" and not settings.get(
        "metadata/musicbrainz/contact"
    ):
        lines.append("MusicBrainz contact is not set; add it before online searches.")
    lines.append("Files: " + "/".join((*folders, filename)))
    destination = settings.get("directories/path") or "default Music folder"
    if settings.get("directories/mode") == "ask":
        destination = "ask before extraction"
    lines.append(f"Destination: {destination}")
    cancel.check()
    return "\n".join(lines)
