"""Update only FILE references in explicitly selected CUE sheets."""

import errno
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.cue.constraints import MAX_CUE_BYTES

FILE_LINE = re.compile(r'^(\s*FILE\s+)(?:"([^"]*)"|(\S+))(\s+\S+\s*)$', re.IGNORECASE)


@dataclass(frozen=True)
class CueText:
    codec: str
    bom: str
    lines: tuple[str, ...]
    references: dict[int, tuple[int, int]]


def candidate_codecs(data: bytes) -> tuple[str, ...]:
    if data.startswith(b"\xff\xfe"):
        return ("utf-16-le",)
    if data.startswith(b"\xfe\xff"):
        return ("utf-16-be",)
    if data.startswith(b"\xef\xbb\xbf") or data.isascii():
        return ("utf-8",)
    return ("utf-8", "cp1252", "cp1251")


def read_references(data: bytes, path: Path, codec: str) -> CueText:
    text = data.decode(codec)
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    lines = tuple(text.removeprefix(bom).splitlines(keepends=True))
    references = {}
    for index, line in enumerate(lines):
        match = FILE_LINE.fullmatch(line)
        if match:
            original = match[2] if match[2] is not None else match[3]
            if not original or "\x00" in original:
                raise ValueError("Invalid CUE filename")
            source = path.parent / original.replace("\\", "/")
            # File identity handles aliases and case according to the filesystem.
            # Casefolding would conflate distinct files on case-sensitive volumes.
            try:
                info = source.stat()
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG):
                    raise
                raise ValueError(f'Cannot resolve CUE FILE "{original}"') from error
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f'CUE FILE "{original}" is not a regular file')
            references[index] = (info.st_dev, info.st_ino)
        elif re.match(r"^\s*FILE(?:\s|$)", line, re.IGNORECASE):
            raise ValueError("Malformed CUE FILE declaration")
    if not references:
        raise ValueError("CUE contains no FILE declarations")
    return CueText(codec=codec, bom=bom, lines=lines, references=references)


def rewrite_references(
    text: CueText, path: Path, renamed: dict[tuple[int, int], Path]
) -> bytes:
    # Preserve the BOM, line endings, comments and all non-FILE declarations.
    lines = list(text.lines)
    for index, identity in text.references.items():
        destination = renamed.get(identity)
        if destination is None:
            continue
        relative = Path(os.path.relpath(destination, path.parent)).as_posix()
        if any(c in relative for c in '\r\n"'):
            raise ValueError("New filename cannot be represented in CUE")
        match = FILE_LINE.fullmatch(lines[index])
        assert match is not None
        lines[index] = match[1] + '"' + relative + '"' + match[4]

    try:
        return (text.bom + "".join(lines)).encode(text.codec)
    except UnicodeError as error:
        raise ValueError(
            "New filenames cannot be represented in this CUE's encoding; "
            "save the CUE as UTF-8 with a BOM and review again"
        ) from error


def rewrite_cue(data: bytes, path: Path, names: dict[Path, Path]) -> bytes:
    if len(data) > MAX_CUE_BYTES:
        raise ValueError("CUE exceeds the size limit")

    renamed = {}
    for source, destination in names.items():
        if source != destination:
            info = source.stat()
            renamed[info.st_dev, info.st_ino] = destination
    if not renamed:
        return data

    chosen: CueText | None = None
    rewritten: bytes | None = None
    failure: ValueError | None = None
    for codec in candidate_codecs(data):
        try:
            text = read_references(data, path, codec)
        except ValueError as error:
            if failure is None:
                failure = error
            continue

        result = rewrite_references(text, path, renamed)
        # Legacy text can also be valid UTF-8. Resolving one interpretation is
        # insufficient when another names different files or writes different bytes.
        if chosen is not None and (
            chosen.references != text.references or rewritten != result
        ):
            raise ValueError(
                f"Ambiguous CUE encoding: {path.name}. "
                "Save it as UTF-8 with a BOM and review again"
            )
        chosen, rewritten = text, result

    if rewritten is None:
        raise ValueError(
            f"Cannot resolve FILE references in {path.name}. "
            f"{failure}. Check the filenames and CUE text encoding; "
            "save it as UTF-8 with a BOM if needed"
        ) from failure
    return rewritten
