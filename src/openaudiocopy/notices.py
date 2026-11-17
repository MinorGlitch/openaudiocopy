"""Read local licenses for the application and its installed dependencies."""

import re
import sysconfig
from collections import deque
from dataclasses import dataclass
from importlib.metadata import Distribution, PackageNotFoundError, distribution
from importlib.resources import files
from pathlib import Path, PurePath

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


@dataclass(frozen=True)
class LicenseNotice:
    title: str
    text: str


def application_license() -> LicenseNotice:
    text = (
        files("openaudiocopy")
        .joinpath("licenses", "GPL-3.0-only.txt")
        .read_text(encoding="utf-8")
    )
    return LicenseNotice("OpenAudioCopy — GNU GPL v3.0", text)


def _dependencies() -> list[tuple[str, Distribution | None]]:
    pending = deque([("openaudiocopy", frozenset[str]())])
    visited: set[tuple[str, frozenset[str]]] = set()
    installed: dict[str, Distribution | None] = {}

    while pending:
        name, extras = pending.popleft()
        name = canonicalize_name(name)
        key = name, extras
        if key in visited:
            continue
        visited.add(key)

        try:
            package = distribution(name)
        except PackageNotFoundError:
            installed[name] = None
            continue

        if name != "openaudiocopy":
            installed[name] = package

        for text in package.requires or ():
            requirement = Requirement(text)
            if requirement.marker is not None and not any(
                requirement.marker.evaluate({"extra": extra}) for extra in extras | {""}
            ):
                continue
            pending.append((requirement.name, frozenset(requirement.extras)))

    return sorted(installed.items())


def _is_notice(path: PurePath) -> bool:
    if "licenses" in path.parts and any(
        part.endswith(".dist-info") for part in path.parts
    ):
        return True
    name = path.name.upper()
    return name.startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE"))


def _package_notices(package: Distribution) -> tuple[LicenseNotice, ...]:
    name = package.metadata.get("Name", "Unknown component")
    title = f"{name} {package.version}"
    texts = []
    for path in sorted(package.files or (), key=str):
        if _is_notice(PurePath(str(path))):
            try:
                text = package.locate_file(path).read_text(encoding="utf-8")
            except OSError, UnicodeError:
                text = "This license file is missing or cannot be read."
            texts.append(LicenseNotice(f"{title} / {path.name}", text))

    if texts:
        return tuple(texts)

    # Some Qt wheels declare licenses without including the standard texts.
    # Keep copies from Qt's source release so those texts are available offline.
    declared = package.metadata.get("License-Expression") or package.metadata.get(
        "License", "No license was specified."
    )
    if canonicalize_name(name).startswith(("pyside6", "shiboken6")):
        for identifier in ("LGPL-3.0-only", "GPL-2.0-only", "GPL-3.0-only"):
            if identifier in re.findall(r"[A-Za-z0-9.+-]+", declared):
                text = (
                    files("openaudiocopy")
                    .joinpath("licenses", "qt", f"{identifier}.txt")
                    .read_text(encoding="utf-8")
                )
                texts.append(LicenseNotice(f"{title} / {identifier}", text))

    if texts:
        return tuple(texts)
    return (
        LicenseNotice(
            title,
            f"{title}\n\nLicense: {declared}\n\n"
            "This installation does not include a license text for this component.",
        ),
    )


def third_party_notices() -> tuple[LicenseNotice, ...]:
    notices = []
    for name, package in _dependencies():
        if package is None:
            notices.append(LicenseNotice(name, "This component is not installed."))
            continue

        try:
            if name == "openaudiocopy-kernels":
                for title, filename in (
                    ("pybind11", "PYBIND11.txt"),
                    ("KISS FFT", "KISSFFT.txt"),
                    ("libebur128", "LIBEBUR128.txt"),
                ):
                    text = (
                        files("openaudiocopy_kernels")
                        .joinpath("licenses", filename)
                        .read_text(encoding="utf-8")
                    )
                    notices.append(LicenseNotice(title, text))
            else:
                notices.extend(_package_notices(package))
        except OSError:
            notices.append(LicenseNotice(name, "This license file cannot be read."))

    python_license = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
    if python_license.is_file():
        notices.append(
            LicenseNotice("Python", python_license.read_text(encoding="utf-8"))
        )
    else:
        bundled_license = files("openaudiocopy").joinpath(
            "licenses", "python", "LICENSE.txt"
        )
        if bundled_license.is_file():
            notices.append(
                LicenseNotice("Python", bundled_license.read_text(encoding="utf-8"))
            )

    sqlite_notice = files("openaudiocopy").joinpath("licenses", "SQLite.txt")
    notices.append(LicenseNotice("SQLite", sqlite_notice.read_text(encoding="utf-8")))
    sox_notice = files("openaudiocopy").joinpath("licenses", "SoX.txt")
    notices.append(
        LicenseNotice("SoX spectrogram palette", sox_notice.read_text(encoding="utf-8"))
    )
    return tuple(sorted(notices, key=lambda item: item.title.casefold()))


def available_notices(*, third_party: bool) -> tuple[LicenseNotice, ...]:
    """Keep a missing notice readable in the dialog instead of failing to open it."""
    try:
        if third_party:
            return third_party_notices()
        return (application_license(),)
    except OSError, PackageNotFoundError:
        return (
            LicenseNotice(
                "License unavailable",
                "The license file is missing or cannot be read.",
            ),
        )
