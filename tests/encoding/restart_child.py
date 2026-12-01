"""Child process used to interrupt real encodes without running Python cleanup."""

import os
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

# The child runs as tests.encoding.restart_child; shared helpers live in tests/.
sys.path.insert(0, str(Path(__file__).parents[1]))

from support.encoding import PNG, pcm_input, request

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioTags, front_cover
from openaudiocopy.encoding import flac
from openaudiocopy.encoding import publication as encoding_publication
from openaudiocopy.encoding.model import EncodingSnapshot, EncodingStatus
from openaudiocopy.encoding.pcm_files import PcmFiles
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.store import JobStore


def main() -> None:
    root, stage = Path(sys.argv[1]), sys.argv[2]
    source = pcm_input(root / ".audio")
    planned = replace(
        request(source, root / "output.flac"),
        tags=AudioTags(
            values=(("ARTIST", "First"), ("ARTIST", "Second")),
            pictures=front_cover(PNG),
        ),
    )
    if stage == "validation":
        flac.verify_flac = lambda *_args, **_kwargs: os._exit(71)
    if stage == "encoding":
        patch.object(
            flac.FlacAdapter, "encode", staticmethod(lambda *_args: os._exit(71))
        ).start()
    if stage in ("prepared", "completed"):
        original = JobStore.save_publication

        def save(self: JobStore, identifier: str, document: dict) -> None:
            original(self, identifier, document)
            if stage == "prepared" or document["complete"]:
                os._exit(71)

        JobStore.save_publication = save
    if stage == "linked":
        original_place = encoding_publication.place

        def place(source: Path, destination: Path) -> None:
            original_place(source, destination)
            os._exit(71)

        patch.object(encoding_publication, "place", place).start()
    if stage == "state":
        original_update = JobStore.update

        def update(
            self: JobStore, snapshot: EncodingSnapshot, *, request_changed: bool = False
        ) -> None:
            original_update(self, snapshot, request_changed=request_changed)
            if snapshot.status == EncodingStatus.COMPLETE:
                os._exit(71)

        JobStore.update = update
    if stage == "cleanup":
        PcmFiles.discard = lambda *_args, **_kwargs: os._exit(71)

    queue = EncodingQueue(database=root / "encoding.sqlite3")
    if stage == "queued":
        queue.pause(True)
    identifiers = queue.submit((planned,), CancellationToken())
    if stage == "queued":
        os._exit(71)
    queue.wait(identifiers, CancellationToken())
    raise AssertionError("The selected interruption did not occur")


if __name__ == "__main__":
    main()
