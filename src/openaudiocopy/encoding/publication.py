"""Journal file publication before effects; recover by content, not path guesses."""

from contextlib import suppress
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.outputs.publication import place
from openaudiocopy.outputs.replacement import file_sha256

from .model import EncodingSnapshot
from .pcm_files import sync_directory, sync_file
from .store import JobStore


class InvalidDependency(ValueError):
    def __init__(self, identifier: str, message: str) -> None:
        self.identifier = identifier
        super().__init__(message)


class Publications:
    def __init__(self, store: JobStore) -> None:
        self.store = store

    def remember_file(
        self, identifier: str, path: Path, cancel: CancellationToken
    ) -> None:
        sync_file(path)
        self.store.save_publication(
            identifier,
            {
                "complete": True,
                "items": [
                    dict(
                        destination=str(path),
                        source=str(path),
                        sha256=file_sha256(path, cancel),
                    )
                ],
            },
        )

    def prepared(self, identifier: str) -> bool:
        return self.store.publication(identifier) is not None

    def prepare(
        self,
        identifier: str,
        pending: tuple[tuple[Path, Path], ...],
        cancel: CancellationToken,
    ) -> None:
        if self.prepared(identifier):
            raise ValueError("Publication already has a durable intent")
        items = []
        for source, destination in pending:
            cancel.check()
            if destination.exists() or destination.is_symlink():
                raise FileExistsError(destination)
            sync_file(source)
            sync_directory(source.parent)
            items.append(
                dict(
                    source=str(source),
                    destination=str(destination),
                    sha256=file_sha256(source, cancel),
                )
            )
        self.store.save_publication(identifier, dict(items=items, complete=False))

    def finish(self, identifier: str, cancel: CancellationToken) -> tuple[Path, ...]:
        document = self.store.publication(identifier)
        if document is None:
            return ()
        paths = []
        for item in document["items"]:
            cancel.check()
            source, destination = Path(item["source"]), Path(item["destination"])
            if not destination.parent.is_dir():
                raise FileNotFoundError(
                    f"Output volume is unavailable: {destination.parent}"
                )
            if destination.exists() or destination.is_symlink():
                # Moving the file there is what removes its staged name. With
                # that name still present, or other content at the destination,
                # the file belongs to someone else, whatever its bytes.
                if (
                    source.exists()
                    or destination.is_symlink()
                    or file_sha256(destination, cancel) != item["sha256"]
                ):
                    raise FileExistsError(
                        f"Output changed or is owned by another job: {destination}"
                    )
            else:
                if file_sha256(source, cancel) != item["sha256"]:
                    raise ValueError("Staged output changed before publication")
                place(source, destination)
                sync_directory(destination.parent)
            paths.append(destination)
        document["complete"] = True
        self.store.save_publication(identifier, document)
        self.cleanup(identifier)
        return tuple(paths)

    def cleanup(self, identifier: str) -> None:
        """Remove the folders the published files were staged in."""
        document = self.store.publication(identifier)
        if not document or not document["complete"]:
            return
        for item in document["items"]:
            staging = Path(item["source"]).parent
            if staging.is_dir() and staging.name.startswith(
                (".encode-", ".cue-", ".companion-")
            ):
                with suppress(OSError):
                    staging.rmdir()

    def validate_task(
        self, snapshot: EncodingSnapshot, cancel: CancellationToken
    ) -> None:
        request = snapshot.request
        replacement = (
            self.store.publication("replace:" + request.batch_id)
            if request.batch_id
            else None
        )
        if replacement and replacement["complete"]:
            items = tuple(
                item
                for item in replacement["items"]
                if item["source"] == str(request.destination)
            )
        else:
            document = self.store.publication(snapshot.identifier)
            items = (
                tuple(document["items"]) if document and document["complete"] else ()
            )
        try:
            if not items:
                raise ValueError("No completed publication record")
            for item in items:
                destination = Path(item["destination"])
                if destination.is_symlink():
                    raise ValueError("File was replaced by a link")
                if file_sha256(destination, cancel) != item["sha256"]:
                    raise ValueError("File content changed")
        except (OSError, ValueError) as error:
            raise InvalidDependency(
                snapshot.identifier,
                f"Completed output needs attention: {request.destination.name}: "
                f"{error}",
            ) from error
