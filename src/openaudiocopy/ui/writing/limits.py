"""EAC's questions before writing past the CD standard or the disc's capacity."""

from dataclasses import dataclass

from PySide6.QtWidgets import QMessageBox, QWidget

from openaudiocopy.core.writing.devices import (
    CANNOT_OVERBURN,
    CANNOT_WRITE_SHORT,
    WritableMedia,
    write_limits,
)
from openaudiocopy.core.writing.disc_types import DiscType, find_disc_type
from openaudiocopy.core.writing.model import WritePlan
from openaudiocopy.devices.writing.disc_types import DiscTypeStore

from .dialogs import cd_time

TITLE = "CD Write Options"
SHORT_TRACKS = (
    "At least one track is shorter than 4 seconds,\n\n"
    "which is illegal for audio CDs !\n\n"
    "Do you want to ignore this limitation ?"
)
UNTESTED = (
    "You want to write more data on this untested CD-R than allowed.\n\n"
    "This could result in a incomplete CD !\n\n"
    "Do you really want to continue ?"
)


@dataclass(frozen=True, slots=True)
class Answers:
    short_tracks: bool
    overburn: bool


def saved_disc_type(
    store: DiscTypeStore | None, media: WritableMedia
) -> tuple[DiscType | None, str]:
    """The saved CD-R type of the inserted disc, and why none could be read."""
    if store is None:
        return None, ""
    try:
        types = store.load()
    except (OSError, ValueError) as error:
        return None, f"Saved CD-R types could not be read: {error}"
    details = media.details
    found = find_disc_type(
        types, media.capacity, details.atip_lead_in, details.manufacturer
    )
    return found, ""


def ask_write_limits(
    parent: QWidget,
    plan: WritePlan,
    media: WritableMedia,
    disc_type: DiscType | None,
) -> Answers | None:
    """Ask EAC's questions; None when the user answers No to one of them."""
    limits = write_limits(plan, media, disc_type)

    if limits.short_tracks:
        if media.capabilities.short_tracks is False:
            QMessageBox.warning(parent, TITLE, CANNOT_WRITE_SHORT + ".")
            return None
        if not _ask(parent, SHORT_TRACKS):
            return None

    if limits.past_nominal and not media.capabilities.overburn:
        QMessageBox.warning(parent, TITLE, CANNOT_OVERBURN + ".")
        return None
    if limits.past_tested is not None:
        tested = limits.past_tested
        question = (
            f"This '{tested.name}' CD-R has a tested maximum capacity\n\n"
            f"of {cd_time(tested.overburn)} ! You want to write more than the "
            "tested maximum limit !\n\n"
            "Do you really want to continue ?"
        )
        if not _ask(parent, question):
            return None
    elif limits.past_untested and not _ask(parent, UNTESTED):
        return None

    return Answers(
        short_tracks=bool(limits.short_tracks),
        overburn=limits.past_nominal,
    )


def _ask(parent: QWidget, text: str) -> bool:
    answer = QMessageBox.question(
        parent,
        TITLE,
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes
