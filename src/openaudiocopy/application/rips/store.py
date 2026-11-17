"""Small saved-rip job records alongside the existing durable publication journal."""

import shutil
from pathlib import Path
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs.replacement import ReplacementJournal, file_sha256

from .model import RipInput, RipPlan


class RipStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.jobs = JobStore(path)
        self.journal = ReplacementJournal(self.jobs)
        for summary in self.summaries():
            if summary["status"] in ("Verifying", "Repairing"):
                record = self.record(summary["id"])
                record["status"] = "Interrupted"
                self.save(record)

    def records(self) -> tuple[dict, ...]:
        index = self.jobs.publication("saved-rips") or {"ids": []}
        return tuple(self.record(key) for key in index["ids"])

    def summaries(self) -> tuple[dict, ...]:
        index = self.jobs.publication("saved-rips") or {"ids": [], "summaries": {}}
        return tuple(index["summaries"][key] for key in index["ids"])

    def record(self, identifier: str) -> dict:
        record = self.jobs.publication("rip:" + identifier)
        if record is None:
            raise ValueError("Saved-rip job was not found")
        return record

    def save(self, record: dict) -> None:
        report = record["report"]
        if report and record["status"] == "Repaired":
            report = report["repair"]["after"]
        ar_text = ""
        if report:
            total = len(report["tracks"])
            matched = sum(
                t["accuraterip"]["status"] == "Verified"
                or bool((t["accuraterip"].get("pressings") or {}).get("matches"))
                for t in report["tracks"]
            )
            ar_text = f"{matched}/{total} verified"
        with self.jobs.transaction():
            self.jobs.save_publication("rip:" + record["id"], record)
            index = self.jobs.publication("saved-rips")
            assert index is not None
            index["summaries"][record["id"]] = {
                "id": record["id"],
                "name": Path(record["paths"][0]).name,
                "status": record["status"],
                "ar": ar_text,
                "ctdb": report["ctdb"]["status"] if report else "",
            }
            self.jobs.save_publication("saved-rips", index)

    def add(self, request: RipInput) -> str:
        identifier = uuid4().hex
        with self.jobs.transaction():
            index = self.jobs.publication("saved-rips") or {"ids": [], "summaries": {}}
            if len(index["ids"]) >= 1000:
                raise ValueError("The saved-rip queue is limited to 1,000 albums")
            index["ids"].append(identifier)
            self.jobs.save_publication("saved-rips", index)
            self.save(
                {
                    "id": identifier,
                    "paths": [str(p.absolute()) for p in request.paths],
                    "encoding": request.cue_encoding,
                    "confirmed": request.tracks_confirmed,
                    "first_sector": request.first_sector,
                    "status": "Queued",
                    "error": "",
                    "report": None,
                    "hashes": None,
                }
            )
        return identifier

    def request(self, identifier: str) -> RipInput:
        record = self.record(identifier)
        return RipInput(
            paths=tuple(Path(p) for p in record["paths"]),
            cue_encoding=record["encoding"],
            tracks_confirmed=record["confirmed"],
            first_sector=record["first_sector"],
        )

    def freeze(self, identifier: str, plan: RipPlan) -> None:
        hashes = {str(f.source.path): f.sha256 for f in plan.files}
        if plan.cue_sha256 is not None:
            hashes[str(plan.request.paths[0])] = plan.cue_sha256
        record = self.record(identifier)
        layout = [
            [t.start for t in plan.layout.tracks],
            plan.layout.lead_out,
        ]
        if record.get("layout") is not None and record["layout"] != layout:
            raise ValueError("Album layout changed since this job was first checked")
        if record["hashes"] is not None and record["hashes"] != hashes:
            raise ValueError("Album files changed since this job was first checked")
        record["hashes"] = hashes
        record["layout"] = layout
        self.save(record)

    def cleanup_work(self, identifier: str) -> None:
        record = self.record(identifier)
        working = record.get("working")
        if working is None:
            return
        path = Path(working["path"])
        if path.exists() or path.is_symlink():
            stat = path.stat(follow_symlinks=False)
            if path.is_symlink() or [stat.st_dev, stat.st_ino] != working["identity"]:
                raise ValueError("Repair temporary directory was replaced")
            shutil.rmtree(path)
        elif not path.parent.is_dir():
            raise FileNotFoundError("Repair output volume is unavailable")
        record.pop("working", None)
        self.save(record)

    def resume_publication(self, identifier: str, cancel: CancellationToken) -> bool:
        publication = self.jobs.publication("replace:" + identifier)
        if publication is None:
            self.cleanup_work(identifier)
            return False
        record = self.record(identifier)
        destinations = {item["destination"] for item in publication["items"]}
        # A changed CUE must stop replacement before any audio is published.
        for name, expected in record["hashes"].items():
            if name not in destinations and file_sha256(Path(name), cancel) != expected:
                raise ValueError("Album layout file changed since review")

        self.journal.validate_working_directory(identifier)
        self.journal.finish(identifier, cancel)
        # Once publication commits, cancellation cannot turn it into a failed save.
        finished = CancellationToken()
        record = self.record(identifier)
        destinations = set()
        for item in publication["items"]:
            destination = Path(item["destination"])
            destinations.add(str(destination))
            if file_sha256(destination, finished) != item["sha256"]:
                raise ValueError("Repaired file changed since publication")
        for name, expected in record["hashes"].items():
            if (
                name not in destinations
                and file_sha256(Path(name), finished) != expected
            ):
                raise ValueError("Album layout file changed since review")
        record["status"], record["error"] = "Repaired", ""
        record["report"]["repair"]["status"] = "Published"
        self.save(record)
        try:
            self.journal.cleanup_completed(identifier, cancel)
        except (OSError, ValueError, JobCancelled) as error:
            record["error"] = f"Repair completed; cleanup needs attention: {error}"
            self.save(record)
        else:
            record.pop("working", None)
            self.save(record)
        return True

    def remove(self, identifier: str, cancel: CancellationToken) -> None:
        publication = self.jobs.publication("replace:" + identifier)
        if publication:
            if publication["complete"]:
                self.journal.cleanup_completed(identifier, cancel)
            else:
                self.journal.discard(identifier)
                self.journal.cleanup_discarded(identifier)
        else:
            self.cleanup_work(identifier)
        with self.jobs.transaction():
            index = self.jobs.publication("saved-rips") or {"ids": []}
            index["ids"].remove(identifier)
            index["summaries"].pop(identifier)
            self.jobs.save_publication("saved-rips", index)

    def close(self) -> None:
        self.jobs.close()
