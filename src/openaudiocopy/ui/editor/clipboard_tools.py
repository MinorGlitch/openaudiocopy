"""Clipboard processing starts workers and leaves publication to preview/apply."""

from typing import TYPE_CHECKING

from openaudiocopy.application.editor.clipboard import (
    prepare_mix,
    prepare_template_replacement,
)
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

from .extended_parameters import choose_mix

if TYPE_CHECKING:
    from .window import EditorWindow


class ClipboardTools:
    def __init__(self, window: EditorWindow) -> None:
        self.window = window

    def mix(self) -> None:
        window = self.window
        clipboard = window.commands.clipboard
        if not window.editable() or clipboard is None:
            return
        document = window.document
        assert document is not None
        channels = (3, 1, 2)[window.channels.currentIndex()]
        settings = choose_mix(channels, window)
        if settings is None or not window.editable():
            return
        region = window.selected_region(whole_if_empty=False)
        if not region.frames:
            end = min(document.snapshot.frames, region.start + clipboard.frames)
            region = SampleRange(region.start, SampleFramePosition(end))
        if not region.frames:
            window.status.setText("Select audio to mix with the clipboard")
            return

        window._operation = "preview"
        window._operation_region = region
        window._operation_channels = channels
        window.preview_effect_settings = None
        window.select(region.start, region.end)
        window.start_operation(
            lambda cancel: prepare_mix(
                document,
                clipboard,
                region,
                settings,
                cancel,
                lambda done, total: window.worker_progress.report(
                    "Mixing", done, total
                ),
            )
        )
        window.status.setText("Preparing mix…")
        window.refresh()

    def find_replace(self) -> None:
        window = self.window
        clipboard = window.commands.clipboard
        if not window.editable() or clipboard is None:
            return
        document = window.document
        assert document is not None
        region = window.selected_region(whole_if_empty=False)
        channels = (3, 1, 2)[window.channels.currentIndex()]
        window._operation = "find_replace"
        window._operation_channels = channels
        window.preview_effect_settings = None
        window.start_operation(
            lambda cancel: prepare_template_replacement(
                document,
                clipboard,
                region,
                cancel,
                channels=channels,
                progress=lambda done, total: window.worker_progress.report(
                    "Finding clipboard audio", done, total
                ),
            )
        )
        window.status.setText("Finding clipboard audio…")
        window.refresh()
