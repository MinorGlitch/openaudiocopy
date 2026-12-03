"""Translate optical extraction metadata into source-independent encoding jobs."""

from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.id3 import CommentMode, comment_text
from openaudiocopy.core.models.output import AudioFile, OutputMode
from openaudiocopy.core.models.tags import edit_tag_fields, overlay_tags
from openaudiocopy.core.planning.emphasis import disc_regions, output_regions
from openaudiocopy.core.planning.naming import album_values
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.tagging.id3 import encoder_credit, table_of_contents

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

    # EAC's comment choice. The CRC is known only once the audio is read, so
    # the encoder fills that one in.
    if plan.comment.mode not in (CommentMode.CD_COMMENT, CommentMode.CRC):
        number = (
            plan.naming_metadata.first_track
            + file.spans[0].track_number
            - plan.layout.tracks[0].number
        )
        overrides["COMMENT"] = comment_text(
            plan.comment,
            cd_comment="",
            track_number=number,
            disc_id=cddb_id(plan.layout),
            crc=None,
        )

    # Display fields replace native values only when the user changed them.
    # Unchanged artist/composer lists remain separate ordered tag values.
    return AudioTags(
        values=edit_tag_fields(values, overrides),
        pictures=plan.tags.pictures,
    )


def extraction_command_fields(
    plan: ExtractionPlan, file: AudioFile
) -> tuple[tuple[str, str], ...]:
    """EAC's placeholder values for a command-line encoder, for one file.

    An image or range is one file named after the album, so its title and
    artist are the album's.
    """
    audio_tracks = sum(t.kind == TrackKind.AUDIO for t in plan.layout.tracks)
    album = album_values(plan.album, plan.naming_metadata, audio_tracks)
    fields = {
        "title": plan.album.title,
        "artist": plan.album.performer,
        "composer": plan.naming_metadata.composer,
    }
    track = next(
        (t for t in plan.tracks if t.source.number == file.spans[0].track_number),
        None,
    )
    number = plan.naming_metadata.first_track
    if track is not None:
        number += track.source.number - plan.layout.tracks[0].number
        if plan.output_mode in (
            OutputMode.TRACKS,
            OutputMode.INDICES,
            OutputMode.CATALOG,
        ):
            fields.update(
                title=track.title,
                artist=track.performer or plan.album.performer,
                composer=track.composer or plan.naming_metadata.composer,
            )
    fields.update(
        tracknr1=str(number),
        tracknr2=f"{number:02d}",
        tracknr3=f"{number:03d}",
        albumtitle=album["albumtitle"],
        albumartist=album["albumartist"],
        albumcomposer=album["albumcomposer"],
        albuminterpret=album["albuminterpret"],
        year=album["year"],
        genre=album["genre"],
        comment=comment_text(
            plan.comment,
            cd_comment=album["comment"],
            track_number=number,
            disc_id=cddb_id(plan.layout),
            crc=None,
        ),
        cddbid=album["cddbid"],
        cdnumber=album["cdnumber"],
        totalcds=album["totalcds"],
        numtracks=album["numtracks"],
    )
    return tuple(fields.items())


def extraction_encoding(plan: ExtractionPlan) -> EncodingPlan:
    return EncodingPlan(
        output=plan.output,
        output_sets=plan.output_sets,
        metadata=tuple(
            FileMetadata(
                file.filename,
                extraction_tags(plan, file),
                output_regions(file, disc_regions(plan.layout)),
                extraction_command_fields(plan, file),
            )
            for file in plan.output.files
        ),
        destination=plan.destination,
        pcm_subdirectory=plan.pcm_subdirectory,
        private_report_paths=plan.private_report_paths,
        playlist=plan.playlist,
        id3=plan.id3,
        crc_comment=plan.comment.mode == CommentMode.CRC,
        disc_toc=table_of_contents(plan.layout),
        encoder_credit=encoder_credit(eac=plan.eac_log_compatibility),
    )
