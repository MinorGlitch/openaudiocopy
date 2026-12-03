"""EAC's offset test CD as a writable project, and receipts for its burns.

The audio is made on demand while the disc is prepared, so no test file is
kept. A receipt records which recorder wrote the disc, with what write
offset, so the disc can be measured later, here or on another reader.
"""

import json
import re
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from openaudiocopy.audiofiles.metadata import FileMetadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.core.writing.model import AudioSlice, DiscProject, DiscTrack
from openaudiocopy.core.writing.offset_test_disc import (
    DISC_NAME,
    TEST_FRAMES,
    offset_test_pcm,
)
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.persistence.documents import report_header, require_document
from openaudiocopy.persistence.records import require_record_fields
from openaudiocopy.preferences.commit import save_group

from .project import OpenProject
from .service import WriteResult
from .sources import DiscSource, GeneratedAudio

RECEIPT_NAME = "calibration.json"
PATTERN = "eac-offset-cd"
MAX_RECEIPT_BYTES = 65536


def validate_test_id(test_id: str) -> None:
    if not isinstance(test_id, str) or not re.fullmatch(r"[a-f0-9]{32}", test_id):
        raise ValueError("Invalid offset test identifier")


def offset_test_project() -> OpenProject:
    """EAC's offset test CD: one track of its generated audio."""
    source = DiscSource(
        audio=GeneratedAudio(
            path=Path(DISC_NAME), frames=TEST_FRAMES, render=offset_test_pcm
        ),
        frames=TEST_FRAMES,
        metadata=FileMetadata(AudioTags()),
    )
    return OpenProject(
        project=DiscProject(
            tracks=(
                DiscTrack(
                    audio=(AudioSlice(source.name, 0, TEST_FRAMES),),
                    title="Offset test",
                ),
            ),
            title=DISC_NAME,
        ),
        sources=(source,),
    )


@dataclass(frozen=True, slots=True)
class CalibrationDisc:
    """One test burn: its receipt folder and the recorder that writes it."""

    test_id: str
    writer_identity: HardwareIdentity
    directory: Path

    def __post_init__(self) -> None:
        validate_test_id(self.test_id)
        if not isinstance(self.writer_identity, HardwareIdentity):
            raise ValueError("Offset test needs a recorder identity")

    @property
    def project(self) -> OpenProject:
        return offset_test_project()

    @property
    def receipt(self) -> Path:
        return self.directory / RECEIPT_NAME


@dataclass(frozen=True, slots=True)
class BurnedCalibrationDisc:
    test: CalibrationDisc
    result: WriteResult

    def __post_init__(self) -> None:
        if (
            not self.result.written
            or self.result.simulated
            or self.result.status != "Written"
            or self.result.verification is not None
            or self.result.verification_status != "Not requested"
        ):
            raise ValueError("Calibration requires a completed test-disc burn")


def save_test_receipt(
    test: CalibrationDisc,
    result: WriteResult | None = None,
    options: WriteOptions | None = None,
) -> None:
    payload = {
        **report_header("write-offset-test"),
        "pattern": PATTERN,
        "test_id": test.test_id,
        "recorder": asdict(test.writer_identity),
        "options": asdict(options) if options is not None else None,
        "result": asdict(result) if result is not None else None,
    }
    data = json.dumps(payload, default=str, indent=2).encode()
    if len(data) > MAX_RECEIPT_BYTES:
        raise ValueError("Offset test receipt exceeds its size limit")
    save_group(((test.receipt, data),))


def create_test_disc(
    directory: Path,
    writer_identity: HardwareIdentity,
    cancel: CancellationToken,
) -> CalibrationDisc:
    cancel.check()
    test_id = uuid4().hex
    root = directory / f"test-{test_id}"
    root.mkdir(parents=True, exist_ok=False)
    test = CalibrationDisc(
        test_id=test_id, writer_identity=writer_identity, directory=root
    )
    try:
        save_test_receipt(test)
    except BaseException:
        # Keep the preparation failure, not a cleanup error.
        with suppress(OSError):
            root.rmdir()
        raise
    return test


def load_test_disc(path: Path, cancel: CancellationToken) -> BurnedCalibrationDisc:
    cancel.check()
    receipt = path / RECEIPT_NAME if path.is_dir() else path
    with receipt.open("rb") as stream:
        data = stream.read(MAX_RECEIPT_BYTES + 1)
    if len(data) > MAX_RECEIPT_BYTES:
        raise ValueError("Offset test receipt exceeds its size limit")
    try:
        payload = json.loads(data)
        require_document(
            payload,
            "write-offset-test",
            fields={"writer", "pattern", "test_id", "recorder", "options", "result"},
        )
        if payload["pattern"] != PATTERN:
            raise ValueError(
                "This test disc was written before OpenAudioCopy wrote EAC's "
                "offset test CD; write a new one"
            )
        if payload["result"] is None or payload["options"] is None:
            raise ValueError("This offset test has not been written successfully")
        require_record_fields(WriteOptions, payload["options"])
        options = WriteOptions(**payload["options"])
        if options.write_offset or options.verify or options.simulate:
            raise ValueError("Calibration requires a real zero-correction burn")
        result_values = dict(payload["result"])
        require_record_fields(WriteResult, result_values)
        if any(
            type(result_values[name]) is not bool for name in ("written", "simulated")
        ):
            raise ValueError("Invalid test-disc completion flags")
        if not isinstance(result_values["warnings"], list) or any(
            not isinstance(value, str) for value in result_values["warnings"]
        ):
            raise ValueError("Invalid test-disc writing warnings")
        result_values["warnings"] = tuple(result_values["warnings"])
        if result_values["report"] is not None:
            result_values["report"] = Path(result_values["report"])
        result = WriteResult(**result_values)
        test = CalibrationDisc(
            test_id=payload["test_id"],
            writer_identity=HardwareIdentity(**payload["recorder"]),
            directory=receipt.parent,
        )
        return BurnedCalibrationDisc(test=test, result=result)
    except (KeyError, TypeError, UnicodeError) as error:
        raise ValueError("Malformed offset test receipt") from error
