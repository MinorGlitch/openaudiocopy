"""Dialog-local drafts; choosing another release never commits or loses edits."""

from dataclasses import dataclass

from openaudiocopy.library.model import Artwork
from openaudiocopy.metadata.models import CoverChoice
from openaudiocopy.ui.widgets.metadata_review import ReviewEdit


@dataclass(frozen=True, slots=True)
class MetadataDraft:
    edits: tuple[ReviewEdit, ...]
    cover_choices: tuple[CoverChoice, ...]
    cover_index: int
    selected_artwork: Artwork | None
    saved_artwork: tuple[Artwork, ...]
    use_cover: bool
