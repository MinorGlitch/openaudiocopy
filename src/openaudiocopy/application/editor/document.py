"""Non-destructive editing with immutable previews and exact undo/redo."""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from openaudiocopy.audiofiles.metadata import FileMetadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioPiece, AudioSnapshot
from openaudiocopy.core.editor.effects import Effect
from openaudiocopy.core.editor.emphasis import effect_emphasis
from openaudiocopy.core.loudness.tags import remove_gain
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.units import SampleRange

from .storage import PcmStorage


@dataclass(frozen=True, slots=True)
class Edit:
    before: AudioSnapshot
    after: AudioSnapshot
    label: str


class AudioDocument:
    def __init__(
        self,
        storage: PcmStorage,
        audio: AudioSnapshot,
        metadata: FileMetadata,
        *,
        path: Path | None = None,
        source_sha256: str | None = None,
        history_limit: int = 100,
        unsaved: bool = False,
        protected_source: Path | None = None,
    ) -> None:
        if history_limit < 1:
            raise ValueError("Edit history must retain at least one operation")
        self.storage = storage
        self.snapshot = audio
        self.metadata = metadata
        self.path = path
        self.source_sha256 = source_sha256
        self.history_limit = history_limit
        self.protected_source = protected_source
        self._saved = "" if unsaved else audio.identifier
        self._undo: list[Edit] = []
        self._redo: list[Edit] = []

    @property
    def modified(self) -> bool:
        return self.snapshot.identifier != self._saved

    def check_save_path(self, destination: Path) -> None:
        source = self.protected_source
        if source is None:
            return
        if destination.resolve() == source or (
            destination.exists() and source.exists() and destination.samefile(source)
        ):
            raise ValueError("Save the edited audio under a different name")

    def copy_for_editing(self) -> AudioDocument:
        """Share decoded samples while requiring a separate destination on save."""
        return AudioDocument(
            self.storage,
            self.snapshot,
            self.metadata,
            history_limit=self.history_limit,
            unsaved=True,
            protected_source=self.path or self.protected_source,
        )

    @property
    def undo_label(self) -> str:
        return self._undo[-1].label if self._undo else ""

    @property
    def redo_label(self) -> str:
        return self._redo[-1].label if self._redo else ""

    def prepare(
        self,
        region: SampleRange,
        blocks: Iterable[bytes],
        frames: int,
        label: str,
        cancel: CancellationToken,
        *,
        effect: Effect | None = None,
    ) -> Edit:
        before = self.snapshot
        before.check_range(region.start, region.frames)
        if before.frames - region.frames + frames > self.storage.maximum_bytes // 4:
            raise ValueError("The edited audio exceeds the document length limit")
        emphasis = (
            effect_emphasis(before, region, effect, cancel)
            if effect is not None
            else ()
        )
        replacement = self.storage.append(blocks, frames, cancel)
        if effect is not None:
            replacement = replace(replacement, emphasis=emphasis)
        return Edit(before, before.replace(region, replacement), label)

    def splice(
        self, region: SampleRange, replacement: AudioSnapshot, label: str
    ) -> None:
        before = self.snapshot
        before.check_range(region.start, region.frames)
        if before.frames - region.frames + replacement.frames > (
            self.storage.maximum_bytes // 4
        ):
            raise ValueError("The edited audio exceeds the document length limit")
        self.commit(Edit(before, before.replace(region, replacement), label))

    def silence(self, region: SampleRange, frames: int) -> None:
        pieces = (AudioPiece(None, 0, frames),) if frames else ()
        emphasis = (
            (EmphasisRegion(0, frames, Emphasis.ABSENT),)
            if frames and self.snapshot.emphasis
            else ()
        )
        self.splice(region, AudioSnapshot(pieces, emphasis=emphasis), "Insert silence")

    def commit(self, edit: Edit) -> None:
        if self.snapshot is not edit.before:
            raise ValueError("The audio changed while this edit was being prepared")
        self.snapshot = edit.after
        self.metadata = replace(self.metadata, tags=remove_gain(self.metadata.tags))
        self._undo.append(edit)
        self._undo = self._undo[-self.history_limit :]
        self._redo.clear()

    def undo(self) -> None:
        if not self._undo:
            return
        edit = self._undo.pop()
        self.snapshot = edit.before
        self._redo.append(edit)

    def redo(self) -> None:
        if not self._redo:
            return
        edit = self._redo.pop()
        self.snapshot = edit.after
        self._undo.append(edit)

    def saved(self, audio: AudioSnapshot, path: Path, sha256: str) -> None:
        self.metadata = replace(self.metadata, tags=remove_gain(self.metadata.tags))
        self.path = path
        self.source_sha256 = sha256
        self._saved = audio.identifier
