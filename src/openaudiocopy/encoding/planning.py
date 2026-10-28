"""Translate optical extraction metadata into source-independent encoding jobs."""

from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.output import AudioFile, OutputMode
from openaudiocopy.core.models.tags import overlay_tags, tag_text
from openaudiocopy.core.planning.plan import ExtractionPlan

from .plan import EncodingPlan, FileMetadata


def extraction_tags(plan: ExtractionPlan, file: AudioFile) -> AudioTags:
    values = plan.tags.values
    overrides = {
        "ALBUM": plan.album.title,
        "ALBUMARTIST": plan.album.performer,
    }
    if plan.output_mode in (
        OutputMode.TRACKS,
        OutputMode.INDICES,
        OutputMode.CATALOG,
    ):
        track = next(
            t for t in plan.tracks if t.source.number == file.spans[0].track_number
        )
        values = overlay_tags(values, track.tags)
        overrides.update(
            {
                "TITLE": track.title,
                "ARTIST": track.performer or plan.album.performer,
                "TRACKNUMBER": str(
                    plan.naming_metadata.first_track
                    + track.source.number
                    - plan.layout.tracks[0].number
                ),
                "TRACKTOTAL": str(
                    sum(t.kind == TrackKind.AUDIO for t in plan.layout.tracks)
                ),
            }
        )
        if file.index_number is not None:
            overrides["INDEX"] = f"{file.index_number:02d}"
        if track.composer and tag_text(values, "COMPOSER") != track.composer:
            overrides["COMPOSER"] = track.composer
    else:
        overrides.update({"TITLE": plan.album.title, "ARTIST": plan.album.performer})

    # Tags are a sequence: inherited fields may contain several values, or
    # even repeated identical values. Only file-specific fields replace them.
    inherited = tuple((key, value) for key, value in values if key not in overrides)
    return AudioTags(
        values=inherited + tuple((k, v) for k, v in overrides.items() if v),
        pictures=plan.tags.pictures,
    )


def extraction_encoding(plan: ExtractionPlan) -> EncodingPlan:
    return EncodingPlan(
        output=plan.output,
        encodings=plan.encodings,
        metadata=tuple(
            FileMetadata(file.filename, extraction_tags(plan, file))
            for file in plan.output.files
        ),
        output_directory=plan.output_directory,
        artifact_directory=plan.artifact_directory,
        private_report_paths=plan.private_report_paths,
    )
