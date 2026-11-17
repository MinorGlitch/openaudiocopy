"""Bounded test audio and restartable receipts for completed calibration burns."""

import json
import re
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.calibration import (
    PATTERN_VERSION,
    TEST_FRAMES,
    pattern_pcm,
    validate_test_id,
)
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.core.writing.model import AudioSlice, DiscProject, DiscTrack
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.outputs.replacement import file_sha256
from openaudiocopy.persistence.documents import report_header, require_document
from openaudiocopy.persistence.records import require_record_fields
from openaudiocopy.preferences.commit import save_group

from .project import OpenProject
from .service import WriteResult
from .sources import DiscSource, inspect_source

RECEIPT_NAME = "calibration.json"
SOURCE_NAME = "offset-test.wav"
MAX_RECEIPT_BYTES = 65536


def _project(source: DiscSource) -> OpenProject:
    return OpenProject(
        project=DiscProject(
            tracks=(
                DiscTrack(
                    audio=(AudioSlice(source.name, 0, TEST_FRAMES),),
                    title="Offset test",
                ),
            ),
            title="OpenAudioCopy offset test",
        ),
        sources=(source,),
    )


@dataclass(frozen=True, slots=True)
class CalibrationDisc:
    test_id: str
    writer_identity: HardwareIdentity
    project: OpenProject
    source_sha256: str

    def __post_init__(self) -> None:
        validate_test_id(self.test_id)
        if not isinstance(self.writer_identity, HardwareIdentity):
            raise ValueError("Offset test needs a recorder identity")
        if not isinstance(self.source_sha256, str) or not re.fullmatch(
            r"[a-f0-9]{64}", self.source_sha256
        ):
            raise ValueError("Offset test needs its complete source digest")
        if len(self.project.sources) != 1:
            raise ValueError("Offset test needs one complete audio source")
        source = self.project.sources[0]
        if (
            source.frames != TEST_FRAMES
            or source.conversion
            or source.audio.path.name != SOURCE_NAME
            or self.project != _project(source)
        ):
            raise ValueError("Offset test layout was changed")

    @property
    def receipt(self) -> Path:
        return self.project.sources[0].audio.path.parent / RECEIPT_NAME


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
        "pattern": PATTERN_VERSION,
        "test_id": test.test_id,
        "recorder": asdict(test.writer_identity),
        "source_sha256": test.source_sha256,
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
    path = root / SOURCE_NAME
    try:
        with path.open("xb") as stream, wave.open(stream, "wb") as audio:
            audio.setparams((2, 2, 44100, TEST_FRAMES, "NONE", "not compressed"))
            for start in range(0, TEST_FRAMES, 16384):
                cancel.check()
                audio.writeframesraw(
                    pattern_pcm(test_id, start, min(16384, TEST_FRAMES - start))
                )
        test = CalibrationDisc(
            test_id=test_id,
            writer_identity=writer_identity,
            project=_project(inspect_source(path, cancel)),
            source_sha256=file_sha256(path, cancel),
        )
        save_test_receipt(test)
        return test
    except BaseException:
        try:
            path.unlink(missing_ok=True)
            root.rmdir()
        except OSError:
            pass  # Keep the preparation/cancellation failure, not a cleanup error.
        raise


def check_test_disc(test: CalibrationDisc, cancel: CancellationToken) -> None:
    source = test.project.sources[0]
    if source.audio.path.stat().st_size != TEST_FRAMES * 4 + 44:
        raise ValueError("Offset test audio changed length")
    if file_sha256(source.audio.path, cancel) != test.source_sha256:
        raise ValueError("Offset test audio changed")
    position = 0

    def compare(block: bytes) -> None:
        nonlocal position
        cancel.check()
        frames = len(block) // 4
        # Sources can choose a larger decode buffer than the pattern generator.
        for first in range(0, frames, 16384):
            count = min(16384, frames - first)
            if block[first * 4 : (first + count) * 4] != pattern_pcm(
                test.test_id, position + first, count
            ):
                raise ValueError("Offset test audio does not match its receipt")
        position += frames

    source.decode(cancel, compare)
    if position != TEST_FRAMES:
        raise ValueError("Offset test audio is incomplete")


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
            fields={
                "writer",
                "pattern",
                "test_id",
                "recorder",
                "source_sha256",
                "options",
                "result",
            },
        )
        if payload["pattern"] != PATTERN_VERSION:
            raise ValueError("Unsupported offset test pattern")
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
        source = inspect_source(receipt.parent / SOURCE_NAME, cancel)
        test = CalibrationDisc(
            test_id=payload["test_id"],
            writer_identity=HardwareIdentity(**payload["recorder"]),
            project=_project(source),
            source_sha256=payload["source_sha256"],
        )
        burned = BurnedCalibrationDisc(test=test, result=result)
        check_test_disc(test, cancel)
        return burned
    except (KeyError, TypeError, UnicodeError) as error:
        raise ValueError("Malformed offset test receipt") from error
