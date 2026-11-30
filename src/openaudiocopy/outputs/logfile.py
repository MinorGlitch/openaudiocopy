"""UTF-16LE extraction logs, with atomic creation, replacement and append."""

import os
import tempfile
from pathlib import Path

from .publication import place

BOM = b"\xff\xfe"
REPORT_SEPARATOR = "\r\n" + "-" * 60 + "\r\n\r\n"


def _normalized(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _body_bytes(text: str) -> bytes:
    normalized = _normalized(text)
    if not normalized.endswith("\n"):
        normalized += "\n"
    return normalized.replace("\n", "\r\n").encode("utf-16-le")


def _decode(data: bytes) -> str:
    if not data.startswith(BOM):
        raise ValueError("Extraction logs must use UTF-16LE with a byte-order mark")
    try:
        return data[len(BOM) :].decode("utf-16-le")
    except UnicodeError as error:
        raise ValueError(
            "The existing extraction log contains invalid UTF-16LE"
        ) from error


def report_bytes(text: str) -> bytes:
    """Encode one report with EAC's byte-order mark and Windows line endings."""
    return BOM + _body_bytes(text)


def read_report(path: Path) -> str:
    """Return display text without exposing file encoding to application callers."""
    return decode_report(path.read_bytes())


def decode_report(data: bytes) -> str:
    """Decode a saved or in-memory report using the same display conventions."""
    return _normalized(_decode(data))


def extend_report(data: bytes, text: str, *, separate: bool = False) -> bytes:
    """Preserve the original bytes when adding a report or a repair outcome."""
    if not data:
        return report_bytes(text)
    previous = _decode(data)
    if not previous:
        return data + _body_bytes(text)

    prefix = data
    if not previous.endswith(("\r", "\n")):
        prefix += "\r\n".encode("utf-16-le")
    if separate:
        prefix += REPORT_SEPARATOR.encode("utf-16-le")
    return prefix + _body_bytes(text)


def _identity(stat: os.stat_result) -> tuple[int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def save_report(
    path: Path, text: str, *, overwrite: bool, append: bool = False
) -> None:
    """Publish complete bytes; a failed append never truncates the original log."""
    if overwrite and append:
        raise ValueError("Choose either replacement or append for an extraction log")
    original = None
    data = report_bytes(text)
    if append:
        try:
            with path.open("rb") as stream:
                original = _identity(os.fstat(stream.fileno()))
                previous = stream.read()
                if _identity(os.fstat(stream.fileno())) != original:
                    raise OSError("The extraction log changed while it was being read")
            data = extend_report(previous, text, separate=True)
        except FileNotFoundError:
            pass

    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            if stream.write(data) != len(data):
                raise OSError("Incomplete extraction-log write")
            stream.flush()
            os.fsync(stream.fileno())

        if original is not None:
            if _identity(path.stat()) != original:
                raise OSError("The extraction log changed before append completed")
            temporary.replace(path)
        elif overwrite:
            temporary.replace(path)
        else:
            place(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
