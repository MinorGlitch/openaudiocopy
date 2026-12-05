"""Find the audio files a CUE sheet's FILE lines name.

A CUE names its files relative to its own folder. Shared rips are often
changed after EAC wrote their CUE: the WAV files compressed, the files renamed
with fuller titles, or the names written on Windows in other letter case. Each
FILE line is looked for in turn:

1. the file as named;
2. the same name in any letter case, with any audio extension OAC reads, as
   foobar2000 and CUETools do;
3. for a CUE with one file per track, the one audio file in that folder whose
   name starts with the same track number, such as "02 - ".

Every line must resolve and no file may serve two lines. One short notice
says how many files stood in; `cue_names` keeps, for each, the name the CUE
gave, for the file list to show. The callers then check each CUE index against
the length of the file found, so a wrong pairing is refused rather than used.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

# Extensions OAC reads as CUE sources.
AUDIO_SUFFIXES = (".flac", ".wav", ".wave", ".m4a", ".mp3", ".opus")
# A leading track number: "02 - Title", "02. Title", "02 Title", "Track 02".
_TRACK_NUMBER = re.compile(r"^(?:track\s*)?(\d{1,2})(?!\d)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class CueFiles:
    # Each FILE line's name with the file used for it.
    paths: dict[str, Path]
    notices: tuple[str, ...] = ()
    # For each file used under another name, the name the CUE gives it.
    cue_names: dict[Path, str] = field(default_factory=dict)


def _named(directory: Path, name: str) -> Path:
    if PureWindowsPath(name).drive and not Path(name).is_absolute():
        raise ValueError(f"The CUE refers to an unavailable Windows path: {name}")
    return directory / name.replace("\\", "/")


def _audio_files(folder: Path) -> list[Path]:
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    return sorted(
        entry
        for entry in entries
        if entry.suffix.lower() in AUDIO_SUFFIXES and entry.is_file()
    )


def _track_number(name: str) -> int | None:
    match = _TRACK_NUMBER.match(Path(name).stem.strip())
    return int(match.group(1)) if match else None


def _same_name(named: Path, files: list[Path]) -> list[Path]:
    stem, exact = named.stem.casefold(), named.name.casefold()
    return [
        path
        for path in files
        if path.name.casefold() == exact or path.stem.casefold() == stem
    ]


def _ambiguous(name: str, choices: list[Path]) -> ValueError:
    listed = ", ".join(path.name for path in choices)
    return ValueError(
        f"The CUE refers to {name}, which is missing; {listed} could each be "
        "meant. Correct the FILE line in the CUE sheet."
    )


def find_cue_sources(
    directory: Path, names: Sequence[str], *, one_per_track: bool
) -> CueFiles:
    """The file for every FILE line, or a clear reason why one has none.

    one_per_track says the CUE has one FILE line per track, as EAC's
    multiple-file CUE sheets do; only then are files paired by number.
    """
    paths: dict[str, Path] = {}
    substituted: list[tuple[str, Path]] = []
    missing: list[tuple[str, Path]] = []

    for name in names:
        named = _named(directory, name)
        if named.is_file():
            paths[name] = named.resolve(strict=True)
            continue
        found = _same_name(named, _audio_files(named.parent))
        if len(found) > 1:
            raise _ambiguous(name, found)
        if found:
            paths[name] = found[0].resolve(strict=True)
            substituted.append((name, paths[name]))
        else:
            missing.append((name, named))

    # Pairing by number needs one file per track, so that the numbers in the
    # names are track numbers and no file can serve two lines.
    if missing and not one_per_track:
        name, named = missing[0]
        raise ValueError(f"The CUE refers to {name}, which is not in {named.parent}")
    used = set(paths.values())
    for name, named in missing:
        number = _track_number(named.name)
        candidates = [
            path.resolve(strict=True)
            for path in _audio_files(named.parent)
            if number is not None and _track_number(path.name) == number
        ]
        candidates = [path for path in candidates if path not in used]
        if not candidates:
            raise ValueError(
                f"The CUE refers to {name}, which is not in {named.parent}"
            )
        if len(candidates) > 1:
            raise _ambiguous(name, candidates)
        paths[name] = candidates[0]
        used.add(candidates[0])
        substituted.append((name, candidates[0]))

    if len(set(paths.values())) != len(paths):
        raise ValueError("Two FILE lines of the CUE sheet lead to the same file")
    cue_names = {path: Path(name.replace("\\", "/")).name for name, path in substituted}
    return CueFiles(
        {name: paths[name] for name in names},
        _notices(substituted),
        cue_names,
    )


def _notices(substituted: list[tuple[str, Path]]) -> tuple[str, ...]:
    """One sentence: how many files stood in, and how many by number alone."""
    if not substituted:
        return ()
    named = [Path(name.replace("\\", "/")) for name, _path in substituted]
    by_number = sum(
        path.stem.casefold() != cue.stem.casefold()
        for cue, (_name, path) in zip(named, substituted, strict=True)
    )
    if len(substituted) == 1:
        cue, path = named[0], substituted[0][1]
        return (f"The CUE names {cue.name}; {path.name} is used.",)
    given = ", ".join(sorted({cue.suffix.lower() for cue in named if cue.suffix}))
    used = ", ".join(sorted({path.suffix.lower() for _name, path in substituted}))
    if not by_number:
        return (f"The CUE names {given} files; the {used} files are used.",)
    return (
        f"{len(substituted)} files have other names than the CUE gives; "
        f"{by_number} {'was' if by_number == 1 else 'were'} matched by track "
        "number. Used Files marks them.",
    )
