"""Translate optical extraction metadata into source-independent encoding jobs."""

from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.output import AudioFile, OutputMode
from openaudiocopy.core.models.tags import edit_tag_fields, overlay_tags
from openaudiocopy.core.planning.emphasis import disc_regions, output_regions
from openaudiocopy.core.planning.plan import ExtractionPlan

from .plan import EncodingPlan, FileMetadata


def extraction_tags(plan: ExtractionPlan, file: AudioFile) -> AudioTags:
    overrides = {"ALBUM": plan.album.title, "ALBUMARTIST": plan.album.performer}
    values = edit_tag_fields(plan.tags.values, overrides)
    album_artists = tuple(
        ("ARTIST", value) for name, value in values if name == "ALBUMARTIST"
    )
    if plan.output_mode in (
        OutputMode.TRACKS,
        OutputMode.INDICES,
        OutputMode.CATALOG,
    ):
        track = next(
            t for t in plan.tracks if t.source.number == file.spans[0].track_number
        )
        values = overlay_tags(
            values,
            tuple(pair for pair in track.tags if pair[0] not in overrides),
        )
        if not track.performer or (
            track.performer == plan.album.performer
            and not any(name == "ARTIST" for name, _ in track.tags)
        ):
            # A track with no separate credit inherits the album's individual
            # artist values, not their joined display text.
            values = tuple(pair for pair in values if pair[0] != "ARTIST")
            values += album_artists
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
        if track.composer:
            overrides["COMPOSER"] = track.composer
    else:
        values = tuple(pair for pair in values if pair[0] != "ARTIST")
        values += album_artists
        overrides.update({"TITLE": plan.album.title, "ARTIST": plan.album.performer})

    # Display fields replace native values only when the user changed them.
    # Unchanged artist/composer lists remain separate ordered tag values.
    return AudioTags(
        values=edit_tag_fields(values, overrides),
        pictures=plan.tags.pictures,
    )


def extraction_encoding(plan: ExtractionPlan) -> EncodingPlan:
    return EncodingPlan(
        output=plan.output,
        encodings=plan.encodings,
        metadata=tuple(
            FileMetadata(
                file.filename,
                extraction_tags(plan, file),
                output_regions(file, disc_regions(plan.layout)),
            )
            for file in plan.output.files
        ),
        output_directory=plan.output_directory,
        pcm_subdirectory=plan.pcm_subdirectory,
        private_report_paths=plan.private_report_paths,
        playlist=plan.playlist,
    )
