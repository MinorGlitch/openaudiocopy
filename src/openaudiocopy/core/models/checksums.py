"""Checksum results describe their audio, purpose and source separately."""

import hashlib
import json
from dataclasses import asdict, dataclass
from enum import StrEnum

from openaudiocopy.persistence.records import require_record_fields


class ChecksumAlgorithm(StrEnum):
    CRC32 = "crc32-iso-hdlc"
    SHA256 = "sha256"
    ACCURATERIP_V1 = "accuraterip-v1"
    ACCURATERIP_V2 = "accuraterip-v2"


class ZeroSamples(StrEnum):
    INCLUDE = "include"
    EXCLUDE_WORDS = "exclude-zero-16bit-words"
    UNKNOWN = "unknown"


class ChecksumPurpose(StrEnum):
    COPY = "copy"
    TEST = "test"
    OUTPUT = "output-integrity"
    VERIFICATION = "verification"


class ResultPresence(StrEnum):
    RECORDED = "recorded"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ChecksumDefinition:
    algorithm: ChecksumAlgorithm
    zero_samples: ZeroSamples = ZeroSamples.INCLUDE
    pcm_format: str = "s16le-stereo-44100"

    def __post_init__(self) -> None:
        if not isinstance(self.algorithm, ChecksumAlgorithm):
            raise ValueError("Unknown checksum algorithm")

        if not isinstance(self.zero_samples, ZeroSamples):
            raise ValueError("Unknown zero-sample policy")

        if self.pcm_format != "s16le-stereo-44100":
            raise ValueError("Unsupported checksum PCM format")

        if (
            self.algorithm
            in (ChecksumAlgorithm.ACCURATERIP_V1, ChecksumAlgorithm.ACCURATERIP_V2)
            and self.zero_samples != ZeroSamples.INCLUDE
        ):
            raise ValueError(
                "AccurateRip always includes zero-valued samples in its window"
            )


@dataclass(frozen=True, slots=True)
class PcmCoverage:
    """Exact addressed input, before the definition's optional zero-word selection.

    start_frame is a disc-relative stereo-frame address. processing identifies
    the transformation recipe; only unprocessed PCM has a defined recipe today.
    complete is None when the source did not record whether padding was needed.
    """

    disc_toc: str
    start_frame: int
    frame_count: int
    read_offset_frames: int = 0
    processing: str = "none"
    complete: bool | None = None

    def __post_init__(self) -> None:
        if len(self.disc_toc) != 64 or any(
            c not in "0123456789abcdef" for c in self.disc_toc
        ):
            raise ValueError("Coverage needs a native TOC fingerprint")

        if any(
            type(v) is not int
            for v in (self.start_frame, self.frame_count, self.read_offset_frames)
        ):
            raise ValueError("Checksum coverage uses integer sample-frame units")

        if (
            self.frame_count <= 0
            or self.processing != "none"
            or (self.complete is not None and type(self.complete) is not bool)
        ):
            raise ValueError("Unsupported checksum audio coverage")


@dataclass(frozen=True, slots=True)
class ChecksumResult:
    track_number: int
    definition: ChecksumDefinition
    purpose: ChecksumPurpose
    value: str
    origin: str
    run_id: str | None = None
    coverage: PcmCoverage | None = None
    presence: ResultPresence = ResultPresence.RECORDED

    def __post_init__(self) -> None:
        if type(self.track_number) is not int or not 1 <= self.track_number <= 99:
            raise ValueError("Checksum track must be between 1 and 99")

        if not isinstance(self.definition, ChecksumDefinition):
            raise ValueError("Checksum definition is required")

        if not isinstance(self.purpose, ChecksumPurpose) or not isinstance(
            self.presence, ResultPresence
        ):
            raise ValueError("Unknown checksum purpose or presence")

        length = 64 if self.definition.algorithm == ChecksumAlgorithm.SHA256 else 8
        if len(self.value) != length or any(
            c not in "0123456789abcdefABCDEF" for c in self.value
        ):
            raise ValueError("Invalid hexadecimal checksum value")

        object.__setattr__(
            self, "value", self.value.upper() if length == 8 else self.value.lower()
        )

        if not self.origin or len(self.origin) > 100 or "\0" in self.origin:
            raise ValueError("Checksum origin is required")

        if self.run_id is not None and (
            not self.run_id or len(self.run_id) > 128 or "\0" in self.run_id
        ):
            raise ValueError("Invalid checksum extraction-run identity")

        if self.origin == "openaudiocopy" and (
            self.run_id is None or self.coverage is None
        ):
            raise ValueError(
                "Computed results need an extraction run and exact coverage"
            )

        if self.coverage is not None and not isinstance(self.coverage, PcmCoverage):
            raise ValueError("Invalid checksum coverage")

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(
            json.dumps(asdict(self), sort_keys=True).encode()
        ).hexdigest()


class ChecksumComparison(StrEnum):
    MATCH = "match"
    MISMATCH = "mismatch"
    NOT_COMPARABLE = "not-comparable"


def compare_checksums(
    left: ChecksumResult, right: ChecksumResult
) -> ChecksumComparison:
    """Compare established coverage and definitions; equality is not verification."""
    if (
        left.track_number != right.track_number
        or left.definition != right.definition
        or left.definition.zero_samples == ZeroSamples.UNKNOWN
        or left.coverage is None
        or left.coverage != right.coverage
        or left.coverage.complete is not True
        or left.presence != ResultPresence.RECORDED
        or right.presence != ResultPresence.RECORDED
    ):
        return ChecksumComparison.NOT_COMPARABLE

    return (
        ChecksumComparison.MATCH
        if left.value == right.value
        else ChecksumComparison.MISMATCH
    )


def result_from_dict(data: object) -> ChecksumResult:
    """Decode the native structured representation, including worker/manifest data."""
    if not isinstance(data, dict):
        raise ValueError("Invalid checksum result")

    require_record_fields(ChecksumResult, data)
    values = dict(data)
    definition = values["definition"]
    if not isinstance(definition, dict):
        raise ValueError("Missing checksum definition")

    require_record_fields(ChecksumDefinition, definition)
    values["definition"] = ChecksumDefinition(
        ChecksumAlgorithm(definition["algorithm"]),
        ZeroSamples(definition["zero_samples"]),
        definition["pcm_format"],
    )
    coverage = values["coverage"]

    if coverage is not None:
        if not isinstance(coverage, dict):
            raise ValueError("Invalid checksum coverage")

        require_record_fields(PcmCoverage, coverage)
        values["coverage"] = PcmCoverage(**coverage)

    values["purpose"] = ChecksumPurpose(values["purpose"])
    values["presence"] = ResultPresence(values["presence"])
    return ChecksumResult(**values)
