"""Relocate picture URI references without accessing the referenced resources."""

import posixpath
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit


def relocate_picture_link(data: bytes, source: Path, destination: Path) -> bytes:
    if source == destination:
        return data
    try:
        reference = data.decode("ascii")
    except UnicodeDecodeError as error:
        raise ValueError("Artwork link must be an ASCII URI") from error
    if any(ord(char) <= 32 or ord(char) == 127 for char in reference):
        raise ValueError("Artwork link contains unescaped spaces or control characters")
    parts = urlsplit(reference)
    if parts.scheme or parts.netloc or parts.path.startswith("/"):
        return data

    resolved = urlsplit(urljoin(source.as_uri(), reference))
    path = resolved.path
    if path == urlsplit(source.as_uri()).path:
        path = urlsplit(destination.as_uri()).path
    elif source.parent == destination.parent:
        return data

    # Work on URI path segments, retaining percent escapes and their meaning.
    # No filesystem stat, image read or network request is needed.
    parent = urlsplit(destination.parent.as_uri()).path
    relative = posixpath.relpath(path, parent)
    if ":" in relative.split("/", 1)[0]:
        relative = "./" + relative
    return urlunsplit(("", "", relative, parts.query, parts.fragment)).encode("ascii")
