"""Resolve a CUE's CD-Text sidecar before metadata reaches writing or splitting."""

from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import CueDocument
from openaudiocopy.core.cue.parser import MAX_CUE_BYTES, parse_cue
from openaudiocopy.core.disc_metadata.cdtext import DiscTextBlock
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.models.tags import overlay_tags, tag_text


@dataclass(frozen=True, slots=True)
class CdTextChoices:
    blocks: tuple[DiscTextBlock, ...]


class CdTextSelectionRequired(ValueError):
    def __init__(self, blocks: tuple[DiscTextBlock, ...]) -> None:
        super().__init__("Choose a CD-Text language before continuing")
        self.choices = CdTextChoices(blocks)


def apply_cdtext(document: CueDocument, block: DiscTextBlock) -> CueDocument:
    """Explicit CUE fields, including empty values, override sidecar defaults."""
    album = tuple(
        (
            {"TITLE": "ALBUM", "ARTIST": "ALBUMARTIST"}.get(field.name, field.name),
            field.value,
        )
        for field in block.fields
        if field.track == 0
    )
    album = overlay_tags(album, document.tags)
    tracks = []
    for track in document.tracks:
        tags = tuple(
            (field.name, field.value)
            for field in block.fields
            if field.track == track.number
        )
        tags = overlay_tags(tags, track.tags)
        tracks.append(
            replace(
                track,
                title=tag_text(tags, "TITLE"),
                performer=tag_text(tags, "ARTIST"),
                composer=tag_text(tags, "COMPOSER"),
                tags=tags,
            ),
        )
    return replace(
        document,
        album=AlbumMetadata(
            title=tag_text(album, "ALBUM"),
            performer=tag_text(album, "ALBUMARTIST"),
        ),
        tags=album,
        tracks=tuple(tracks),
        cdtext_file=None,
    )


def read_cue_text(
    path: Path,
    cancel: CancellationToken,
    *,
    encoding: str = "auto",
    cdtext_block: int | None = None,
) -> tuple[bytes, CueDocument]:
    """Read bounded CUE/CDT files; never infer a preferred language from order."""
    cancel.check()
    path = path.resolve(strict=True)
    with path.open("rb") as stream:
        data = stream.read(MAX_CUE_BYTES + 1)
    return data, parse_cue_text(
        data, path, cancel, encoding=encoding, cdtext_block=cdtext_block
    )


def parse_cue_text(
    data: bytes,
    path: Path,
    cancel: CancellationToken,
    *,
    encoding: str = "auto",
    cdtext_block: int | None = None,
) -> CueDocument:
    """Resolve edited text relative to its intended filename, without saving it."""
    from .cdtext_files import read_cdt

    cancel.check()
    document = parse_cue(data, encoding=encoding)
    if document.cdtext_file is None:
        return document

    name = document.cdtext_file
    if PureWindowsPath(name).drive and not Path(name).is_absolute():
        raise ValueError("The CUE refers to an unavailable Windows CD-Text path")
    text = read_cdt(
        path.parent / name.replace("\\", "/"),
        tuple(track.number for track in document.tracks),
        cancel,
    )
    if not text.blocks:
        raise ValueError("The CD-Text file contains no usable language")
    if cdtext_block is None:
        if len(text.blocks) != 1:
            raise CdTextSelectionRequired(text.blocks)
        block = text.blocks[0]
    else:
        block = next((b for b in text.blocks if b.number == cdtext_block), None)
        if block is None:
            raise ValueError("The selected CD-Text language is no longer available")
    document = apply_cdtext(document, block)
    return replace(document, warnings=(*document.warnings, *text.issues))
