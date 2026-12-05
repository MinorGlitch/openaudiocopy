"""Public one-way EAC profile reader returning only native preferences."""

from pathlib import Path

from openaudiocopy.importing.model import ImportNote, NoteKind, ProfileImport

from .drives import read_drives
from .encoding import ADDITIONAL_NAMING, read_encoding_presets
from .profile_mapping import Mapping
from .profile_reader import WireField, read_fields

_STRUCTURAL = {
    "InitialSettingsBlock",
    "CodecCount",
    "HostCount",
    "ExcludedPluginCount",
    "SavedDriveCount",
    "SavedDriveRecords",
    "SavedDriveExtras",
    "SavedDriveNames",
    "TypedDriveNames",
    "TypedDriveSettings",
    "TypedDriveAccurateRip",
}


def prepare_profile(path: Path) -> ProfileImport:
    return map_fields(read_fields(path))


def map_fields(fields: tuple[WireField, ...]) -> ProfileImport:
    mapping = Mapping(fields)
    settings = mapping.finish()
    outputs = read_encoding_presets(mapping.fields, mapping.used, mapping.notes)
    drives = read_drives(fields, mapping.notes)
    unsupported = set(mapping.fields) - mapping.used - _STRUCTURAL

    for name in sorted(unsupported):
        if name in ADDITIONAL_NAMING:
            mapping.notes.append(
                ImportNote(
                    name,
                    "The additional filename scheme applies only to an imported "
                    "additional encoder; it is omitted.",
                )
            )
            continue
        message = {
            "ID3CommentFieldType": (
                "The comment choice is not imported, since its stored values are "
                "not established; set it on Compression Options → Comment."
            ),
            "LegacyData": "Legacy storage and runtime flags are omitted.",
            "CredentialBlock": (
                "Credentials are omitted; enter them separately if needed."
            ),
            "CodecHighCompression": "Windows codec configuration is unsupported.",
            "CodecAddNoHeader": "Windows codec configuration is unsupported.",
            "UnsupportedExtension": "Unrecognized trailing extension was discarded.",
            "ExcludedPluginNames": (
                "Plugin exclusions need review against installed providers."
            ),
        }.get(
            name,
            "This EAC preference has no supported native equivalent and is omitted.",
        )
        kind = NoteKind.REVIEW if name == "ExcludedPluginNames" else NoteKind.OMITTED
        mapping.notes.append(ImportNote(name, message, kind))

    return ProfileImport(settings, drives, tuple(mapping.notes), outputs)
