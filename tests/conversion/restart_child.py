"""Terminate a file conversion at durable boundaries without graceful cleanup."""

import os
import sys
from pathlib import Path
from unittest.mock import patch

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    Mp3Settings,
    OpusSettings,
    OutputPreset,
)
from openaudiocopy.encoding import publication as encoding_publication
from openaudiocopy.encoding.model import EncodingSnapshot, EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.store import JobStore


def main() -> None:
    root, stage, codec = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    options = (
        ConversionOptions((WAVE_OUTPUT,)) if codec == "wav" else ConversionOptions()
    )
    if codec in ("mp3", "alac", "opus"):
        options = ConversionOptions(
            (
                OutputPreset(
                    identifier=codec,
                    settings={
                        "mp3": Mp3Settings,
                        "alac": AlacSettings,
                        "opus": OpusSettings,
                    }[codec](),
                ),
            )
        )
    plan = prepare_conversion(
        (root / "original.flac",), root, options, CancellationToken()
    )
    (root / "result-directory.txt").write_text(str(plan.directory))
    if stage in ("prepared", "completed"):
        original = JobStore.save_publication

        def save(self: JobStore, identifier: str, document: dict) -> None:
            original(self, identifier, document)
            if stage == "prepared" or document["complete"]:
                os._exit(71)

        patch.object(JobStore, "save_publication", save).start()
    if stage == "linked":
        original_place = encoding_publication.place

        def place(source: Path, destination: Path) -> None:
            original_place(source, destination)
            os._exit(71)

        patch.object(encoding_publication, "place", place).start()
    if stage in ("decoding", "state"):
        original_update = JobStore.update

        def update(
            self: JobStore, snapshot: EncodingSnapshot, *, request_changed: bool = False
        ) -> None:
            original_update(self, snapshot, request_changed=request_changed)
            stop = (
                EncodingStatus.DECODING
                if stage == "decoding"
                else EncodingStatus.COMPLETE
            )
            if snapshot.status == stop:
                os._exit(71)

        patch.object(JobStore, "update", update).start()
    if stage == "queued":
        patch.object(EncodingQueue, "start_pending", lambda *_: os._exit(71)).start()

    queue = EncodingQueue(database=root / "queue.sqlite3")
    run_conversion(plan, queue, CancellationToken())
    raise AssertionError("The selected interruption did not occur")


if __name__ == "__main__":
    main()
