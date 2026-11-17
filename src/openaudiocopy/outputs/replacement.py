"""Replace one job's outputs as a rollback-capable group, without version copies."""

import hashlib
import os
import shutil
from typing import TYPE_CHECKING, Protocol

from openaudiocopy.encoding.pcm_files import file_identity, sync_directory, sync_file

if TYPE_CHECKING:
    from openaudiocopy.encoding.repair_records import RepairRecords
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken


def file_sha256(path: Path, cancel: CancellationToken) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while data := stream.read(262144):
            cancel.check()
            digest.update(data)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class Replacement:
    staged: Path
    destination: Path
    expected_sha256: str | None


@dataclass(frozen=True, slots=True)
class Removal:
    path: Path
    expected_sha256: str


class RollbackError(OSError):
    """The caller must retain the staging directory containing original links."""


class PublicationStore(Protocol):
    def published_file_record(self, destination: Path) -> dict | None: ...
    def save_publication(self, identifier: str, document: dict) -> None: ...
    def publication(self, identifier: str) -> dict | None: ...
    def batch_settled(self, identifier: str) -> bool: ...


class _ImmediatePublication:
    """The same transaction for synchronous operations without restart storage."""

    def __init__(self) -> None:
        self.document: dict | None = None

    def published_file_record(self, destination: Path) -> dict | None:
        return None

    def save_publication(self, identifier: str, document: dict) -> None:
        self.document = document

    def publication(self, identifier: str) -> dict | None:
        return self.document

    def batch_settled(self, identifier: str) -> bool:
        return True


def replace_outputs(
    replacements: tuple[Replacement, ...],
    staging: Path,
    cancel: CancellationToken,
    *,
    removals: tuple[Removal, ...] = (),
) -> None:
    transaction = ReplacementJournal(_ImmediatePublication())
    transaction.register("immediate", replacements, staging, removals=removals)
    transaction.finish("immediate", cancel)


class ReplacementJournal:
    def __init__(self, store: PublicationStore) -> None:
        self.store = store

    def register(
        self,
        batch_id: str,
        replacements: tuple[Replacement, ...],
        staging: Path,
        cleanup_source: Path | None = None,
        *,
        records: RepairRecords | None = None,
        removals: tuple[Removal, ...] = (),
    ) -> None:
        if len({item.destination for item in replacements}) != len(replacements):
            raise ValueError("Repair contains duplicate output destinations")
        destinations = {item.destination for item in replacements}
        removed = {item.path for item in removals}
        if len(removed) != len(removals) or destinations & removed:
            raise ValueError("Output removal contains duplicate or replaced paths")
        items = []
        for item in replacements:
            file_record = self.store.published_file_record(item.staged)
            if file_record is None and item.staged.exists():
                file_record = dict(
                    identity=file_identity(item.staged),
                    sha256=file_sha256(item.staged, CancellationToken()),
                )
            items.append(
                dict(
                    source=str(item.staged),
                    destination=str(item.destination),
                    expected=item.expected_sha256,
                    identity=file_record["identity"] if file_record else None,
                    sha256=file_record["sha256"] if file_record else None,
                )
            )
        items.extend(
            dict(
                source=None,
                destination=str(item.path),
                expected=item.expected_sha256,
                identity=None,
                sha256=None,
            )
            for item in removals
        )
        self.store.save_publication(
            "replace:" + batch_id,
            {
                "complete": False,
                "prepared": False,
                "staging": str(staging),
                "staging_identity": [staging.stat().st_dev, staging.stat().st_ino],
                "cleanup_source": str(cleanup_source) if cleanup_source else None,
                "source_identity": file_identity(cleanup_source)
                if cleanup_source
                else None,
                "cleaned": False,
                "items": items,
                "records": records.document() if records is not None else None,
            },
        )

    def finish(self, batch_id: str, cancel: CancellationToken) -> None:
        key = "replace:" + batch_id
        document = self.store.publication(key)
        if document is None or document["complete"]:
            return
        self.validate_working_directory(batch_id)
        staging = Path(document["staging"])
        rollback = staging / "rollback"
        rollback.mkdir(exist_ok=True)
        if not document["prepared"]:
            if document["records"] is not None:
                from openaudiocopy.encoding.repair_records import (
                    complete_repair_records,
                )
                from openaudiocopy.encoding.store import JobStore

                assert isinstance(self.store, JobStore)
                complete_repair_records(self.store, document, cancel)
            self.store.save_publication(key, document)
            for index, item in enumerate(document["items"]):
                cancel.check()
                destination = Path(item["destination"])
                if item["source"] is not None:
                    source = Path(item["source"])
                    sync_file(source)
                    if item["identity"] is None:
                        file_record = self.store.published_file_record(source)
                        if file_record is None:
                            raise ValueError(
                                "Repair output has no completed validation record"
                            )
                        item["identity"], item["sha256"] = (
                            file_record["identity"],
                            file_record["sha256"],
                        )
                    if (
                        file_identity(source) != item["identity"]
                        or file_sha256(source, cancel) != item["sha256"]
                    ):
                        raise ValueError(
                            "Validated repair output changed before replacement"
                        )
                backup = rollback / str(index)
                if item["expected"] is None:
                    if destination.exists() or destination.is_symlink():
                        raise FileExistsError(destination)
                    item["original"] = None
                else:
                    if file_sha256(destination, cancel) != item["expected"]:
                        raise ValueError(
                            f"Output changed since repair review: {destination.name}"
                        )
                    item["original"] = file_identity(destination)
                    if backup.exists():
                        if file_identity(backup) != item["original"]:
                            raise ValueError("Repair rollback file changed")
                    else:
                        os.link(destination, backup)
                item["backup"] = str(backup)
            sync_directory(rollback)
            document["prepared"] = True
            self.store.save_publication(key, document)

        # No encoder executes here. Every replacement was independently validated.
        # Keep both staged and original links until the commit record is durable.
        committed = []
        try:
            for item in document["items"]:
                cancel.check()
                destination = Path(item["destination"])
                actual = (
                    file_identity(destination)
                    if destination.exists() or destination.is_symlink()
                    else None
                )
                if actual == item["identity"]:
                    if (
                        actual is not None
                        and file_sha256(destination, cancel) != item["sha256"]
                    ):
                        raise ValueError("Repaired output changed during publication")
                    committed.append(item)
                    continue
                if actual != item["original"]:
                    raise ValueError(
                        f"Output changed before replacement: {destination.name}"
                    )
                if (
                    actual is not None
                    and file_sha256(destination, cancel) != item["expected"]
                ):
                    raise ValueError(
                        f"Output changed before replacement: {destination.name}"
                    )
                if item["source"] is None:
                    destination.unlink()
                else:
                    source = Path(item["source"])
                    if (
                        file_identity(source) != item["identity"]
                        or file_sha256(source, cancel) != item["sha256"]
                    ):
                        raise ValueError("Staged repair output changed")
                    if actual is None:
                        os.link(source, destination)
                    else:
                        swap = Path(item["backup"]).with_suffix(".new")
                        if swap.exists():
                            if file_identity(swap) != item["identity"]:
                                raise ValueError("Repair replacement link changed")
                        else:
                            os.link(source, swap)
                        os.replace(swap, destination)
                committed.append(item)
                sync_directory(destination.parent)
        except BaseException:
            failures = []
            for item in reversed(committed):
                try:
                    self._restore(item)
                except (OSError, ValueError) as error:
                    failures.append(str(error))
            if failures:
                raise RollbackError(
                    f"Output rollback needs attention; originals remain in {rollback}: "
                    + "; ".join(failures)
                ) from None
            raise
        document["complete"] = True
        self.store.save_publication(key, document)

    def validate_cleanup(
        self, batch_id: str, cancel: CancellationToken | None = None
    ) -> bool:
        """Check all completed repair files before removing any recovery files."""
        cancel = cancel if cancel is not None else CancellationToken()
        document = self.store.publication("replace:" + batch_id)
        if not document or not document["complete"] or document.get("cleaned"):
            return False
        for item in document["items"]:
            cancel.check()
            destination = Path(item["destination"])
            if item["source"] is None:
                if destination.exists() or destination.is_symlink():
                    raise ValueError("Removed output reappeared; cleanup was withheld")
            elif (
                file_identity(destination) != item["identity"]
                or file_sha256(destination, cancel) != item["sha256"]
            ):
                raise ValueError("Repaired output changed; cleanup was withheld")
        self.validate_working_directory(batch_id)
        if document.get("cleanup_source"):
            source = Path(document["cleanup_source"])
            if (source.exists() or source.is_symlink()) and (
                file_identity(source) != document["source_identity"]
            ):
                raise ValueError("Repair source changed; it was retained")
        return True

    def cleanup(self, batch_id: str, cancel: CancellationToken | None = None) -> None:
        # Automatic cleanup waits for the workers to finish their bookkeeping.
        if self.store.batch_settled(batch_id):
            self.cleanup_completed(batch_id, cancel)

    def cleanup_completed(
        self, batch_id: str, cancel: CancellationToken | None = None
    ) -> None:
        if not self.validate_cleanup(batch_id, cancel):
            return
        key = "replace:" + batch_id
        document = self.store.publication(key)
        assert document is not None
        staging = Path(document["staging"])
        if staging.exists():
            # Publication is already committed. Backup removal belongs to cleanup,
            # so a deletion failure cannot turn a successful save into a failure.
            for item in document["items"]:
                backup = Path(item["backup"])
                if backup.exists() and file_identity(backup) == item["original"]:
                    backup.unlink()
            shutil.rmtree(staging)
            sync_directory(staging.parent)
        if document.get("cleanup_source"):
            source = Path(document["cleanup_source"])
            if source.exists():
                if file_identity(source) != document["source_identity"]:
                    raise ValueError("Repair source changed; it was retained")
                source.unlink()
                sync_directory(source.parent)
                if not any(source.parent.iterdir()):
                    source.parent.rmdir()
        document["cleaned"] = True
        document.pop("cleanup_error", None)
        self.store.save_publication(key, document)

    def validate_working_directory(self, batch_id: str) -> None:
        document = self.store.publication("replace:" + batch_id)
        if not document:
            return
        staging = Path(document["staging"])
        if staging.exists() or staging.is_symlink():
            stat = staging.stat(follow_symlinks=False)
            if (
                staging.is_symlink()
                or [stat.st_dev, stat.st_ino] != document["staging_identity"]
            ):
                raise ValueError("Repair working directory was replaced")
        elif not staging.parent.is_dir():
            raise FileNotFoundError("Repair output volume is unavailable")

    def validate_discard(self, batch_id: str) -> None:
        self.validate_working_directory(batch_id)
        document = self.store.publication("replace:" + batch_id)
        if not document:
            return
        if document["complete"]:
            self.validate_cleanup(batch_id)
            return
        if document["prepared"]:
            for item in document["items"]:
                self._validate_restore(item)

    def discard(self, batch_id: str) -> None:
        self.validate_discard(batch_id)
        document = self.store.publication("replace:" + batch_id)
        if not document or document["complete"] or not document["prepared"]:
            return
        for item in reversed(document["items"]):
            self._restore(item)

    @staticmethod
    def _validate_restore(item: dict) -> bool:
        destination = Path(item["destination"])
        actual = (
            file_identity(destination)
            if destination.exists() or destination.is_symlink()
            else None
        )
        if actual == item["original"]:
            return False
        if actual != item["identity"]:
            raise ValueError("Repair output changed; rollback needs attention")
        if item["original"] is not None:
            backup = Path(item["backup"])
            if file_identity(backup) != item["original"]:
                raise ValueError(
                    "Original repair output changed; rollback needs attention"
                )
            restore = backup.with_suffix(".restore")
            if (restore.exists() or restore.is_symlink()) and (
                file_identity(restore) != item["original"]
            ):
                raise ValueError("Repair rollback link changed")
        return True

    def _restore(self, item: dict) -> None:
        if not self._validate_restore(item):
            return
        destination = Path(item["destination"])
        if item["original"] is None:
            destination.unlink()
        else:
            backup = Path(item["backup"])
            restore = backup.with_suffix(".restore")
            # A crash may have left this exact original-file link ready to install.
            if not restore.exists():
                os.link(backup, restore)
            os.replace(restore, destination)
        sync_directory(destination.parent)

    def cleanup_discarded(self, batch_id: str) -> None:
        document = self.store.publication("replace:" + batch_id)
        if not document:
            return
        if document["complete"]:
            # Explicit discard has stopped every consumer. It must also finish a
            # commit interrupted before the workers could mark themselves settled.
            self.cleanup_completed(batch_id)
            return
        staging = Path(document["staging"])
        if not staging.parent.is_dir():
            raise FileNotFoundError("Repair output volume is unavailable")
        if staging.exists():
            stat = staging.stat(follow_symlinks=False)
            if (
                staging.is_symlink()
                or [stat.st_dev, stat.st_ino] != document["staging_identity"]
            ):
                raise ValueError("Repair working directory was replaced")
            shutil.rmtree(staging)
            sync_directory(staging.parent)
        document["discarded"] = True
        self.store.save_publication("replace:" + batch_id, document)
