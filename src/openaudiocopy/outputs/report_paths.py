"""Path privacy at the reporting boundary, independent of live filesystem paths."""

import ntpath
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePath, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from openaudiocopy.core.jobs.model import JobResult

# Detect possible paths in unstructured diagnostics. Suppress that diagnostic
# rather than guess where a path with spaces/quotes ends and leak the remainder.
_PATH_IN_TEXT = re.compile(
    r"(?<![\w])[A-Za-z]:\S|\\\\|"
    r"(?:^|[\s\"'=(:,\[<>])(?:/|\\|~[/\\]|\.\.[/\\])"
)
_PATH_FIELDS = frozenset(
    {
        "path",
        "filename",
        "source_filename",
        "cue_path",
        "log_path",
        "files",
        "identifier",
    }
)
_FOLDER_FIELDS = frozenset(
    {"directory", "destination", "output_directory", "report_directory"}
)
_DIAGNOSTIC_FIELDS = frozenset(
    {
        "error",
        "message",
        "detail",
        "warnings",
        "options",
        "offset_description",
        "version",
    }
)


def _path(value: str | PurePath) -> PurePath:
    text = str(value)
    windows = PureWindowsPath(text)
    if windows.drive or text.startswith(("\\", "//")):
        return PureWindowsPath(ntpath.normpath(text))
    return PurePosixPath(posixpath.normpath(text))


@dataclass(frozen=True, slots=True)
class ReportPaths:
    root: PurePath | str | None
    private: bool = True

    @classmethod
    def for_job(cls, job: JobResult) -> ReportPaths:
        private = job.details.private_report_paths if job.details else True
        return cls(job.directory, private)

    def _relative(self, path: PurePath) -> str | None:
        if path.is_absolute() and self.root is not None:
            root = _path(self.root)
            if type(path) is type(root) and path.is_relative_to(root):
                return path.relative_to(root).as_posix()
        elif not path.anchor and not any(p in ("..", "~") for p in path.parts):
            return path.as_posix()
        return None

    def file(self, value: str | PurePath) -> str:
        if not self.private or not str(value):
            return str(value)
        path = _path(value)
        return self._relative(path) or path.name or "[file]"

    def folder(self, value: str | PurePath) -> str:
        if not self.private or not str(value):
            return str(value)
        return self._relative(_path(value)) or "[folder]"

    def executable(self, value: str | PurePath) -> str:
        if not self.private or not str(value):
            return str(value)
        return _path(value).name or "[encoder]"

    def diagnostic(self, text: str) -> str:
        if self.private and _PATH_IN_TEXT.search(text):
            return "Details containing file paths omitted by privacy setting"
        return text

    def document(self, data: Mapping[str, object]) -> dict[str, object]:
        """Project a saved report; never modify the job used for I/O or retries."""
        return {key: self._value(value, key) for key, value in data.items()}

    def _value(self, value: object, field: str) -> object:
        if isinstance(value, dict):
            return {key: self._value(item, str(key)) for key, item in value.items()}
        if isinstance(value, (tuple, list)):
            return [self._value(item, field) for item in value]
        if isinstance(value, PurePath):
            if field in _FOLDER_FIELDS:
                return self.folder(value)
            if field == "executable":
                return self.executable(value)
            return self.file(value)
        if isinstance(value, str):
            if field in _PATH_FIELDS:
                return self.file(value)
            if field in _FOLDER_FIELDS:
                return self.folder(value)
            if field == "executable":
                return self.executable(value)
            if field in _DIAGNOSTIC_FIELDS:
                return self.diagnostic(value)
        return value
