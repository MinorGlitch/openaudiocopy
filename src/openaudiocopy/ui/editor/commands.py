"""Editing commands translate selected ranges into document operations."""

from collections.abc import Iterator
from typing import TYPE_CHECKING

from openaudiocopy.application.editor.document import Edit
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.editor.effects import (
    Effect,
    Pop,
    find_pops,
    profile_noise,
    render_effect,
)
from openaudiocopy.core.editor.peaks import scan_peak
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

from .effect_controls import choose_pop_settings
from .parameters import choose_effect
from .selection_dialogs import PopResultsDialog, choose_silence

if TYPE_CHECKING:
    from .window import EditorWindow

# A copied snapshot keeps its working samples alive until the next copy.
_clipboard: AudioSnapshot | None = None


class EditorCommands:
    def __init__(self, window: EditorWindow) -> None:
        self.window = window
        self.pop_results: PopResultsDialog | None = None

    @property
    def can_paste(self) -> bool:
        return _clipboard is not None

    @property
    def clipboard(self) -> AudioSnapshot | None:
        return _clipboard

    def copy(self, *, cut: bool = False) -> None:
        global _clipboard
        if self.window.document is None or self.window.working() or self.window.preview:
            return
        if cut and not self.window.editable():
            return
        region = self.window.selected_region(whole_if_empty=False)
        if not region.frames:
            return
        _clipboard = self.window.document.snapshot.slice(region.start, region.frames)
        if cut:
            self.delete()
        self.window.refresh()

    def paste(self) -> None:
        if not self.window.editable() or _clipboard is None:
            return
        assert self.window.document is not None
        region = self.window.selected_region(whole_if_empty=False)
        try:
            self.window.document.splice(region, _clipboard, "Paste")
            self.window.changed_audio()
            self.window.select(region.start, region.start + _clipboard.frames)
        except ValueError as error:
            self.window.status.setText(str(error))

    def delete(self) -> None:
        if not self.window.editable():
            return
        assert self.window.document is not None
        region = self.window.selected_region(whole_if_empty=False)
        if region.frames:
            self.window.document.splice(region, AudioSnapshot(()), "Delete")
            self.window.changed_audio()
            self.window.select(region.start, region.start)

    def insert_silence(self) -> None:
        if not self.window.editable():
            return
        frames = choose_silence(self.window)
        if frames is not None and self.window.editable():
            assert self.window.document is not None
            region = self.window.selected_region(whole_if_empty=False)
            try:
                self.window.document.silence(region, frames)
                self.window.changed_audio()
                self.window.select(region.start, region.start + frames)
            except ValueError as error:
                self.window.status.setText(str(error))

    def undo(self) -> None:
        if self.window.editable() and self.window.document:
            self.window.document.undo()
            self.window.changed_audio()

    def redo(self) -> None:
        if self.window.editable() and self.window.document:
            self.window.document.redo()
            self.window.changed_audio()

    def effect(self, name: str, *, whole_file: bool = False) -> None:
        if not self.window.editable():
            return
        assert self.window.document is not None
        channels = (3, 1, 2)[self.window.channels.currentIndex()]
        try:
            effect = choose_effect(
                name, channels, self.window.noise_profile, self.window
            )
            if effect is None or not self.window.editable():
                return
            self.preview_effect(name, effect, whole_file=whole_file)
        except (ValueError, OSError) as error:
            self.window.status.setText(str(error))

    def preview_effect(
        self, name: str, effect: Effect, *, whole_file: bool = False
    ) -> None:
        if not self.window.editable():
            return
        doc = self.window.document
        assert doc is not None
        if whole_file:
            region = SampleRange(
                SampleFramePosition(0), SampleFramePosition(doc.snapshot.frames)
            )
        else:
            region = self.window.selected_region()
        source = doc.snapshot

        def process(cancel: CancellationToken) -> Edit:
            def blocks() -> Iterator[bytes]:
                done = 0
                for block in render_effect(source, region, effect, cancel):
                    done += len(block) // 4
                    self.window.worker_progress.report(name, done, region.frames)
                    yield block

            return doc.prepare(
                region,
                blocks(),
                region.frames,
                name,
                cancel,
                effect=effect,
            )

        self.window._operation = "preview"
        self.window.preview_effect_settings = effect
        self.window._operation_region = region
        self.window._operation_channels = effect.channels
        self.window.start_operation(process)
        self.window.status.setText(f"Preparing {name.lower()} preview…")
        self.window.refresh()

    def find_peak(self, *, play: bool = False) -> None:
        window = self.window
        if window.document is None or window.working() or window.preview:
            return
        source = window.document.snapshot
        channels = (3, 1, 2)[window.channels.currentIndex()]
        window._operation = "play_peak" if play else "peak"
        window.start_operation(
            lambda cancel: scan_peak(
                source,
                cancel,
                channels=channels,
                progress=lambda done, total: window.worker_progress.report(
                    "Finding peak", done, total
                ),
            )
        )
        window.status.setText("Finding peak…")
        window.refresh()

    def apply_preview(self) -> None:
        if (
            self.window.preview is None
            or self.window.working()
            or self.window.document is None
        ):
            return
        self.window.document.commit(self.window.preview)
        self.window.preview = None
        self.window.changed_audio()
        self.window.status.setText(
            "Edit applied. The source file is unchanged until you save."
        )

    def discard_preview(self) -> None:
        if self.window.preview is not None and not self.window.working():
            self.window.preview = None
            self.window.changed_audio()
            self.window.status.setText("Preview discarded.")

    def capture_noise(self) -> None:
        if self.window.document is None or self.window.working() or self.window.preview:
            return
        source, region = (
            self.window.document.snapshot,
            self.window.selected_region(whole_if_empty=False),
        )
        self.window._operation = "noise"
        self.window._operation_region = region
        self.window.start_operation(
            lambda cancel: profile_noise(source, region, cancel)
        )
        self.window.status.setText("Measuring selected noise…")
        self.window.refresh()

    def find_pops(self) -> None:
        if self.window.document is None or self.window.working() or self.window.preview:
            return
        options = choose_pop_settings(self.window)
        if options is None or self.window.document is None or self.window.working():
            return
        sensitivity, maximum_frames = options
        source, region = self.window.document.snapshot, self.window.selected_region()
        channels = (3, 1, 2)[self.window.channels.currentIndex()]
        self.window._operation = "pops"
        self.window._operation_region = region
        self.window.start_operation(
            lambda cancel: find_pops(
                source,
                region,
                cancel,
                sensitivity_db=sensitivity,
                maximum_frames=maximum_frames,
                channels=channels,
            )
        )
        self.window.status.setText("Looking for possible pops…")
        self.window.refresh()

    def show_pops(self) -> None:
        if self.window.working():
            return
        if self.pop_results is None:
            self.pop_results = PopResultsDialog(
                self.window.pop_model, self.select_pop, self.window
            )
        self.pop_results.show()
        self.pop_results.raise_()
        self.pop_results.activateWindow()

    def close_results(self) -> None:
        if self.pop_results is not None:
            self.pop_results.close()

    def select_pop(self, index: int) -> None:
        pop = self.window.pop_choices.itemData(index)
        if isinstance(pop, Pop):
            self.window.select(pop.region.start, pop.region.end)
            self.window.view.set_range(pop.region.start - 2205, pop.region.end + 2205)
