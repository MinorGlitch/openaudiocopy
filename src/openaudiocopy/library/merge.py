"""Explicit library merge decisions. No database or user-interface dependencies."""

from dataclasses import dataclass, fields, replace
from enum import StrEnum

from openaudiocopy.core.models.tags import overlay_tags

from .model import AlbumMetadata, DiscRecord, TrackRecord


class MergeMode(StrEnum):
    FILL_MISSING = "fill_missing"
    USE_IMPORTED = "use_imported"
    SEPARATE = "separate"
    SKIP = "skip"


@dataclass(frozen=True, slots=True)
class Conflict:
    field: str
    existing: str
    incoming: str


def conflicts(existing: DiscRecord, incoming: DiscRecord) -> tuple[Conflict, ...]:
    result: list[Conflict] = []

    def compare(
        prefix: str,
        a: AlbumMetadata | TrackRecord,
        b: AlbumMetadata | TrackRecord,
    ) -> None:
        for attribute in fields(a):
            old, new = getattr(a, attribute.name), getattr(b, attribute.name)

            if old not in (None, "") and new not in (None, "") and old != new:
                result.append(Conflict(prefix + attribute.name, str(old), str(new)))

    compare("album.", existing.metadata, incoming.metadata)
    tracks = {track.number: track for track in existing.tracks}

    for track in incoming.tracks:
        if track.number in tracks:
            compare(f"track.{track.number}.", tracks[track.number], track)

    if (
        existing.artwork
        and incoming.artwork
        and {a.digest for a in existing.artwork} != {a.digest for a in incoming.artwork}
    ):
        result.append(
            Conflict("artwork", "Existing artwork", "Additional imported artwork")
        )

    if existing.checksums and set(incoming.checksums) - set(existing.checksums):
        result.append(
            Conflict(
                "checksum history", "Stored results", "Additional results retained"
            )
        )

    return tuple(result)


def merge_records(
    existing: DiscRecord, incoming: DiscRecord, mode: MergeMode
) -> DiscRecord:
    if mode not in (MergeMode.FILL_MISSING, MergeMode.USE_IMPORTED):
        raise ValueError("This decision does not merge records")

    def combine[T: (AlbumMetadata, TrackRecord)](old: T, new: T) -> T:
        updates = {}

        for attribute in fields(old):
            a, b = getattr(old, attribute.name), getattr(new, attribute.name)
            if attribute.name == "tags":
                updates["tags"] = (
                    overlay_tags(a, b)
                    if mode == MergeMode.USE_IMPORTED
                    else overlay_tags(b, a)
                )
                continue

            if (mode == MergeMode.USE_IMPORTED and b is not None) or (
                a in (None, "") and b not in (None, "")
            ):
                updates[attribute.name] = b

        return replace(old, **updates)

    tracks = {track.number: track for track in existing.tracks}

    for track in incoming.tracks:
        tracks[track.number] = (
            combine(tracks[track.number], track) if track.number in tracks else track
        )

    artwork = list(existing.artwork)
    known = {(art.digest, art.role) for art in artwork}

    for art in incoming.artwork:
        if (art.digest, art.role) not in known:
            artwork.append(art)
            known.add((art.digest, art.role))

    return replace(
        existing,
        metadata=combine(existing.metadata, incoming.metadata),
        tags=overlay_tags(existing.tags, incoming.tags)
        if mode == MergeMode.USE_IMPORTED
        else overlay_tags(incoming.tags, existing.tags),
        tracks=tuple(tracks[number] for number in sorted(tracks)),
        lead_out=existing.lead_out
        if existing.lead_out is not None
        else incoming.lead_out,
        identifiers=tuple(
            sorted(set(existing.identifiers) | set(incoming.identifiers))
        ),
        artwork=tuple(artwork),
        checksums=tuple(dict.fromkeys((*existing.checksums, *incoming.checksums))),
    )
