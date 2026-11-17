"""A retained copy image can be reused only while its files still match."""

import json
from dataclasses import dataclass, replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.outputs.replacement import file_sha256
from openaudiocopy.persistence.documents import report_header, require_document

from .project import OpenProject
from .storage import load_project, save_project


@dataclass(frozen=True, slots=True)
class CopyImage:
    receipt: Path
    opened: OpenProject
    source_device: str
    source_media: str
    source_toc: str
    image: Path
    image_sha256: str
    warnings: tuple[str, ...] = ()


def save_copy(image: CopyImage, cancel: CancellationToken) -> None:
    root = image.receipt.parent.resolve()
    audio = image.image.resolve().relative_to(root)
    project = root / "copy.oacdisc"
    save_project(image.opened, project, cancel)
    data = {
        **report_header("cd-copy"),
        "source_device": image.source_device,
        "source_media": image.source_media,
        "source_toc": image.source_toc,
        "image": str(audio),
        "image_sha256": image.image_sha256,
        "project_sha256": file_sha256(project, cancel),
        "warnings": image.warnings,
    }
    temporary = image.receipt.with_suffix(".tmp")
    cancel.check()
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(image.receipt)


def load_copy(path: Path, cancel: CancellationToken) -> CopyImage:
    path = path.resolve(strict=True)
    with path.open("rb") as stream:
        payload = stream.read(65537)
    if len(payload) > 65536:
        raise ValueError("The copy record exceeds its size limit")
    try:
        data = json.loads(payload)
        require_document(
            data,
            "cd-copy",
            fields={
                "writer",
                "source_media",
                "source_toc",
                "image",
                "image_sha256",
                "warnings",
                "source_device",
                "project_sha256",
            },
        )
        if not all(
            isinstance(data[key], str) and data[key]
            for key in ("source_device", "source_media", "source_toc", "image")
        ):
            raise ValueError("Invalid CD copy identity")
        warnings = data["warnings"]
        if not isinstance(warnings, list) or any(
            not isinstance(s, str) for s in warnings
        ):
            raise ValueError("Invalid CD copy notices")
        image = (path.parent / data["image"]).resolve(strict=True)
        if not image.is_relative_to(path.parent) or image == path:
            raise ValueError("The copy image is outside its working folder")
        project = path.parent / "copy.oacdisc"
        if file_sha256(project, cancel) != data["project_sha256"]:
            raise ValueError("The retained CD copy project changed")
        opened = load_project(project, cancel)
        if len(opened.sources) != 1 or opened.sources[0].audio.path != image:
            raise ValueError("The copy project refers to a different audio file")
        if file_sha256(image, cancel) != data["image_sha256"]:
            raise ValueError("The retained CD copy audio changed")
        return CopyImage(
            receipt=path,
            opened=replace(opened, notices=tuple(warnings)),
            source_device=data["source_device"],
            source_media=data["source_media"],
            source_toc=data["source_toc"],
            image=image,
            image_sha256=data["image_sha256"],
            warnings=tuple(warnings),
        )
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Invalid CD copy record") from error


def discard_copy(image: CopyImage, cancel: CancellationToken) -> None:
    checked = load_copy(image.receipt, cancel)
    if checked != image:
        raise ValueError("The retained CD copy changed")
    cancel.check()
    # Remove only this copy's checked audio. Keep the extraction report and do
    # not recursively delete a folder that might now contain other user files.
    checked.image.unlink()
    (checked.receipt.parent / "copy.oacdisc").unlink()
    checked.receipt.unlink()
