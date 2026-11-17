"""Version-one disc projects store explicit slices and checked source identities."""

import json
import os
from dataclasses import asdict
from pathlib import Path
from tempfile import mkstemp
from typing import Any

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.model import (
    AudioSlice,
    DiscProject,
    DiscTrack,
    plan_disc,
)
from openaudiocopy.persistence.documents import document_header, require_document
from openaudiocopy.persistence.records import require_record_fields

from .project import OpenProject
from .sources import inspect_source

MAX_PROJECT_BYTES = 2 * 1024**2


def save_project(opened: OpenProject, path: Path, cancel: CancellationToken) -> None:
    plan_disc(opened.project)
    records = []
    for source in {s.name: s for s in opened.sources}.values():
        cancel.check()
        source.audio.check_identity()
        records.append({"path": source.name, "identity": source.audio.identity})
    payload = json.dumps(
        {
            **document_header("disc-project"),
            "disc": asdict(opened.project),
            "sources": records,
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    if len(payload) > MAX_PROJECT_BYTES:
        raise ValueError("The disc project exceeds the size limit")
    cancel.check()
    descriptor, name = mkstemp(prefix=".oac-disc-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        cancel.check()
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_project(path: Path, cancel: CancellationToken) -> OpenProject:
    with path.open("rb") as stream:
        payload = stream.read(MAX_PROJECT_BYTES + 1)
    if len(payload) > MAX_PROJECT_BYTES:
        raise ValueError("The disc project exceeds the size limit")
    try:
        data = json.loads(payload)
        require_document(data, "disc-project", fields={"sources", "disc"})
        records = data["sources"]
        if not isinstance(records, list) or not 1 <= len(records) <= 4096:
            raise ValueError("Invalid disc sources")
        sources = []
        for record in records:
            cancel.check()
            source = inspect_source(Path(record["path"]), cancel)
            if list(source.audio.identity) != record["identity"]:
                raise ValueError(
                    f"Source changed since project save: {source.audio.path.name}"
                )
            sources.append(source)
        if len({s.name for s in sources}) != len(sources):
            raise ValueError("Duplicate disc source")
        disc = data["disc"]
        require_record_fields(DiscProject, disc)
        tracks = tuple(_track(value) for value in disc.pop("tracks"))
        prefix = tuple(AudioSlice(**value) for value in disc.pop("prefix"))
        project = DiscProject(tracks=tracks, prefix=prefix, **disc)
        plan = plan_disc(project)
        available = {s.name: s.frames for s in sources}
        for track in plan.tracks:
            for piece in track.audio:
                if piece.source is not None and (
                    piece.source not in available
                    or piece.start + piece.frames > available[piece.source]
                ):
                    raise ValueError("Disc audio lies outside its source")
        return OpenProject(project, tuple(sources))
    except (
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as error:
        raise ValueError("Invalid disc project") from error


def _track(value: dict[str, Any]) -> DiscTrack:
    require_record_fields(DiscTrack, value)
    return DiscTrack(
        audio=tuple(AudioSlice(**piece) for piece in value.pop("audio")),
        indices=tuple(value.pop("indices")),
        **value,
    )
