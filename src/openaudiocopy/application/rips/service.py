"""Cancellable album jobs; audio algorithms and native file formats stay separate."""

import tempfile
from pathlib import Path

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode, ResourceClient

from .model import Progress, RipCheck
from .prepare import prepare_rip, validate_sources
from .repair import RipRepair, assess_repair, stage_repair
from .report import verification_report
from .store import RipStore
from .verification import verify_rip


class RipService:
    def __init__(self, store: RipStore, resources: ResourceClient) -> None:
        self.store = store
        self.accuraterip = AccurateRipProvider(resources)
        self.ctdb = CTDBProvider(resources)

    def check(
        self,
        identifier: str,
        mode: FetchMode,
        cancel: CancellationToken,
        progress: Progress = lambda *_: None,
    ) -> RipCheck | None:
        try:
            if self.store.resume_publication(identifier, cancel):
                return None
            record = self.store.record(identifier)
            record["status"], record["error"] = "Verifying", ""
            self.store.save(record)
            plan = prepare_rip(self.store.request(identifier), cancel, progress)
            self.store.freeze(identifier, plan)
            result = verify_rip(
                plan, self.accuraterip, self.ctdb, mode, cancel, progress
            )
        except BaseException as error:
            self._failed(identifier, error)
            raise
        record = self.store.record(identifier)
        record["status"] = "Checked"
        record["report"] = verification_report(result)
        record["references"] = (
            [
                {"id": entry.identifier, "confidence": entry.confidence}
                for entry in result.ctdb.database.entries
                if entry.confidence > 0 and entry.recovery_url
            ]
            if result.ctdb is not None and result.ctdb.database is not None
            else []
        )
        self.store.save(record)
        return result

    def check_many(
        self,
        identifiers: tuple[str, ...],
        mode: FetchMode,
        cancel: CancellationToken,
        progress: Progress = lambda *_: None,
    ) -> None:
        for identifier in identifiers:
            cancel.check()
            try:
                self.check(identifier, mode, cancel, progress)
            except JobCancelled:
                raise
            except Exception:
                continue

    def assess(
        self,
        identifier: str,
        entry_id: int,
        mode: FetchMode,
        cancel: CancellationToken,
        progress: Progress = lambda *_: None,
    ) -> RipRepair:
        checked = self.check(identifier, mode, cancel, progress)
        if checked is None:
            raise ValueError("This repair has already been published")
        progress("Checking possible corrections", 0, 0)
        return assess_repair(checked, entry_id, self.ctdb, mode, cancel)

    def apply(
        self,
        identifier: str,
        proposal: RipRepair,
        mode: FetchMode,
        cancel: CancellationToken,
        progress: Progress = lambda *_: None,
    ) -> None:
        try:
            self._apply(identifier, proposal, mode, cancel, progress)
        except BaseException as error:
            self._failed(identifier, error)
            raise

    def _apply(
        self,
        identifier: str,
        proposal: RipRepair,
        mode: FetchMode,
        cancel: CancellationToken,
        progress: Progress,
    ) -> None:
        if self.store.jobs.publication("replace:" + identifier) is not None:
            self.store.resume_publication(identifier, cancel)
            return
        plan = proposal.original.plan
        self.store.freeze(identifier, plan)
        validate_sources(plan, cancel)
        if len({f.source.identity[0] for f in plan.files}) != 1:
            raise ValueError("Repair requires the album files to be on one filesystem")
        self.store.cleanup_work(identifier)
        parent = plan.files[0].source.path.parent
        staging = Path(tempfile.mkdtemp(prefix=".oac-rip-repair-", dir=parent))
        stat = staging.stat()
        record = self.store.record(identifier)
        record["working"] = {
            "path": str(staging),
            "identity": [stat.st_dev, stat.st_ino],
        }
        record["status"], record["error"] = "Repairing", ""
        self.store.save(record)
        registered = False
        try:
            replacements, checked = stage_repair(
                proposal, staging, self.accuraterip, self.ctdb, mode, cancel, progress
            )
            after = verification_report(checked)
            for saved, original in zip(after["files"], plan.files, strict=True):
                saved["name"] = original.source.path.name
            record["report"]["repair"] = {
                "status": "Prepared",
                "entry_id": proposal.repair.entry_id,
                "confidence": proposal.repair.confidence,
                "offset_frames": proposal.repair.offset_frames,
                "recovery_sha256": proposal.recovery.source_sha256,
                "corrected_frames": len(
                    {c.word // 2 for c in proposal.repair.corrections}
                ),
                "corrections": [
                    {"word": c.word, "xor": c.xor_value}
                    for c in proposal.repair.corrections
                ],
                "after": after,
            }
            # Review and every validated replacement become durable together.
            with self.store.jobs.transaction():
                self.store.journal.register(identifier, replacements, staging)
                self.store.save(record)
            registered = True
            progress("Replacing repaired files", 0, 0)
            self.store.resume_publication(identifier, cancel)
        finally:
            if not registered:
                self.store.cleanup_work(identifier)

    def _failed(self, identifier: str, error: BaseException) -> None:
        record = self.store.record(identifier)
        record["status"] = (
            "Cancelled" if isinstance(error, JobCancelled) else "Needs attention"
        )
        record["error"] = str(error)
        self.store.save(record)
