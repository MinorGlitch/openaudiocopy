"""Preview metadata that WAV and the actual generated CUE cannot retain."""

from openaudiocopy.core.cue.model import CueDocument
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.models.tags import overlay_tags

from .metadata import resolve_metadata

# These are assigned from the output geometry, not inherited metadata.
_OUTPUT_FIELDS = frozenset({"TRACKNUMBER", "TRACKTOTAL", "INDEX"})
_LABELS = {
    "ALBUM": "album title",
    "ALBUMARTIST": "album artist",
    "TITLE": "track title",
    "ARTIST": "track artist",
    "COMPOSER": "composer",
}


def wave_metadata_warnings(
    document: CueDocument,
    cue_text: str | None,
    *,
    has_artwork: bool,
) -> tuple[str, ...]:
    # Exercise the format's real projection, including scope, repeated fields,
    # quoting and EAC text limits. A second whitelist would drift from the codec.
    recovered = {}
    if cue_text is not None:
        parsed = resolve_metadata(parse_cue(cue_text.encode("utf-8")), {})
        recovered = {
            track.number: overlay_tags(parsed.tags, track.tags)
            for track in parsed.tracks
        }

    lost = set()
    for track in document.tracks:
        before = overlay_tags(document.tags, track.tags)
        after = recovered.get(track.number, ())
        for key in {key for key, _ in before}:
            if key in _OUTPUT_FIELDS:
                continue
            original = tuple(value for name, value in before if name == key)
            exported = tuple(value for name, value in after if name == key)
            if original != exported:
                lost.add(_LABELS.get(key, key.lower().replace("_", " ")))
    if has_artwork:
        lost.add("cover artwork")

    if not lost:
        return ()
    destination = "WAV/CUE" if cue_text is not None else "WAV"
    fields = ", ".join(sorted(lost))
    return (
        f"The {destination} output cannot preserve these fields in full: {fields}. "
        "FLAC output keeps these values.",
    )
