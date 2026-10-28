"""SVG artwork drawn for OpenAudioCopy."""

from importlib.resources import files

from PySide6.QtGui import QIcon


def icon(name: str) -> QIcon:
    return QIcon(str(files("openaudiocopy.ui").joinpath("assets", f"{name}.svg")))
