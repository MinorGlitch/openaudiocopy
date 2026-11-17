"""Terminate real repair work without running exception handlers or cleanup."""

import os
import sys
from pathlib import Path
from unittest.mock import patch

from fixtures.ctdb.repair.helpers import damage

from openaudiocopy.application.rips.model import RipInput
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.replacement import ReplacementJournal

from .helpers import client, wave_file


def main() -> None:
    root, stage = Path(sys.argv[1]), sys.argv[2]
    data = damage()
    paths = (
        wave_file(root / "1.wav", data[: 20 * 2352]),
        wave_file(root / "2.wav", data[20 * 2352 :]),
    )
    store = RipStore(root / "jobs.sqlite3")
    service = RipService(store, client(root))
    identifier = store.add(RipInput(paths, tracks_confirmed=True))
    token = CancellationToken()
    proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
    if stage == "staging":
        from openaudiocopy.application.rips import repair

        original_write = repair.write_repaired

        def write(
            source: FileSource,
            start: int,
            audio_patch: AudioPatch,
            destination: Path,
            cancel: CancellationToken,
        ) -> None:
            original_write(source, start, audio_patch, destination, cancel)
            os._exit(71)

        patch.object(repair, "write_repaired", write).start()
    elif stage == "registered":
        patch.object(ReplacementJournal, "finish", lambda *_: os._exit(71)).start()
    elif stage == "first-file":
        original_replace = os.replace

        def replace(source: Path, destination: Path) -> None:
            original_replace(source, destination)
            if Path(destination).name == "1.wav":
                os._exit(71)

        patch.object(os, "replace", replace).start()
    elif stage == "committed":
        original_save = JobStore.save_publication

        def save(self: JobStore, key: str, document: dict) -> None:
            original_save(self, key, document)
            if key.startswith("replace:") and document.get("complete"):
                os._exit(71)

        patch.object(JobStore, "save_publication", save).start()
    elif stage == "cleanup":
        patch.object(
            ReplacementJournal, "cleanup_completed", lambda *_: os._exit(71)
        ).start()
    service.apply(identifier, proposal, FetchMode.OFFLINE, token)
    raise AssertionError("The interruption did not occur")


if __name__ == "__main__":
    main()
