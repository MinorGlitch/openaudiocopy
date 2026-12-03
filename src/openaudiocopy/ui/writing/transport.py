"""Play, Pause and Stop in the CD Layout Editor, on the application's player.

EAC's Graphical CD Layout has the same three buttons. The layout plays as it
will be written, from the position selected in the list or clicked in the graph.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

from openaudiocopy.application.writing.playback import LayoutPlayback, plan_sector
from openaudiocopy.core.playback.model import PlaybackState
from openaudiocopy.playback.service import PlaybackService

if TYPE_CHECKING:
    from .window import WritingWindow


def bind_layout_playback(
    window: WritingWindow,
    service: PlaybackService,
    available: Callable[[], bool] = lambda: True,
) -> None:
    """Connect the window's transport buttons to the shared player.

    `available` reports whether the player may be used now, for example not
    while the main window is reading a disc.
    """
    current: LayoutPlayback | None = None

    def ours() -> bool:
        return current is not None and service.source is current

    def play() -> None:
        nonlocal current
        if not available() or window.busy or window.opened is None:
            return
        if ours() and service.state == PlaybackState.PAUSED:
            service.pause()
            return
        try:
            playback = LayoutPlayback(window.current_project())
        except ValueError as error:
            window.status.setText(str(error))
            return
        current = playback
        service.play(
            playback,
            playback.playlist,
            playback.position(window.play_start_sector()),
        )

    def pause() -> None:
        if ours():
            service.pause()

    def stop() -> None:
        if ours():
            service.stop()

    def update() -> None:
        playing = ours() and (service.busy or service.state == PlaybackState.PAUSED)
        window.play_button.setEnabled(
            available() and not window.busy and window.opened is not None
        )
        window.pause_button.setEnabled(playing)
        window.stop_button.setEnabled(playing)
        if not playing:
            window.show_play_position(None)

    def update_position() -> None:
        if not ours() or service.playlist is None or current is None:
            return
        _, address = service.playlist.locate(service.position)
        window.show_play_position(plan_sector(address))

    def layout_changed() -> None:
        # The playing audio no longer matches the layout being edited.
        if ours():
            service.stop()
        update()

    def close() -> None:
        service.changed.disconnect(update)
        service.position_changed.disconnect(update_position)
        if ours():
            service.stop()

    window.play_button.clicked.connect(play)
    window.pause_button.clicked.connect(pause)
    window.stop_button.clicked.connect(stop)
    window.layout_changed.connect(layout_changed)
    service.changed.connect(update)
    service.position_changed.connect(update_position)
    window.finished.connect(close)
    update()
