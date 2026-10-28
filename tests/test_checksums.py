"""Checksum definitions, coverage gates and fixed synthetic CRC vectors."""

import base64
import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from openaudiocopy.core.models.checksums import (
    ChecksumAlgorithm,
    ChecksumComparison,
    ChecksumDefinition,
    ChecksumPurpose,
    ChecksumResult,
    PcmCoverage,
    ResultPresence,
    ZeroSamples,
    compare_checksums,
    result_from_dict,
)
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.importing.eac.records import ALPHABET, convert_row
from openaudiocopy.importing.transport import decode_record, encode_record
from openaudiocopy.library.model import DiscRecord, TrackRecord
from openaudiocopy.library.repository import Library


def test_fixed_crc_vectors_and_block_boundaries() -> None:
    evidence = json.loads(
        (Path(__file__).parent / "fixtures/pcm_checksums.json").read_text()
    )

    for fixture in evidence["fixtures"]:
        data = base64.b64decode(fixture["pcm_base64"])

        for size in (4, 12, 2352):
            checksum = PcmChecksums()

            for offset in range(0, len(data), size):
                checksum.update(data[offset : offset + size])

            assert checksum.digest().crc32 == fixture["crc32"], fixture["name"]


def test_purpose_is_not_definition_and_unknown_context_is_not_comparable() -> None:
    copy = ChecksumResult(
        1,
        ChecksumDefinition(ChecksumAlgorithm.CRC32),
        ChecksumPurpose.COPY,
        "A1234567",
        "openaudiocopy",
        "run-1",
        PcmCoverage("0" * 64, 0, 588, complete=True),
    )
    test = replace(copy, purpose=ChecksumPurpose.TEST, run_id="run-2")

    assert compare_checksums(copy, test) == ChecksumComparison.MATCH
    assert (
        compare_checksums(copy, replace(test, value="A1234568"))
        == ChecksumComparison.MISMATCH
    )
    assert test.coverage is not None

    unknown = (
        replace(test, coverage=replace(test.coverage, start_frame=1)),
        replace(test, coverage=replace(test.coverage, read_offset_frames=1)),
        replace(
            test, definition=replace(test.definition, zero_samples=ZeroSamples.UNKNOWN)
        ),
        replace(test, presence=ResultPresence.UNKNOWN),
        replace(test, origin="eac", run_id=None, coverage=None),
    )

    for result in unknown:
        assert compare_checksums(copy, result) == ChecksumComparison.NOT_COMPARABLE

    assert result_from_dict(asdict(copy)) == copy

    with pytest.raises(ValueError, match="extraction run"):
        replace(copy, run_id=None)


@pytest.mark.parametrize(
    "algorithm", [ChecksumAlgorithm.ACCURATERIP_V1, ChecksumAlgorithm.ACCURATERIP_V2]
)
def test_accuraterip_zero_is_a_recorded_native_result_and_survives_storage(
    tmp_path: Path, algorithm: ChecksumAlgorithm
) -> None:
    checksum = ChecksumResult(
        1,
        ChecksumDefinition(algorithm),
        ChecksumPurpose.VERIFICATION,
        "00000000",
        "openaudiocopy",
        "run-1",
        PcmCoverage("0" * 64, 2939, 1177, complete=True),
    )

    assert checksum.presence == ResultPresence.RECORDED
    assert result_from_dict(asdict(checksum)) == checksum
    assert (
        compare_checksums(checksum, replace(checksum, run_id="run-2"))
        == ChecksumComparison.MATCH
    )

    record = DiscRecord(tracks=(TrackRecord(1),), checksums=(checksum,))
    library = Library(tmp_path / "library.sqlite")
    library.commit(library.preview([record]))

    assert library.get(library.list_discs()[0][0]).checksums == (checksum,)

    with pytest.raises(ValueError, match="includes zero"):
        ChecksumDefinition(algorithm, ZeroSamples.EXCLUDE_WORDS)


def test_import_preserves_copy_test_order_zero_ambiguity_and_native_history(
    tmp_path: Path,
) -> None:
    values = (0x12345678, 0x87654321, 0, 0xFFFFFFFF)
    packed = "".join(
        ALPHABET[(value >> shift) & 63] for value in values for shift in range(0, 36, 6)
    )
    record, notes = convert_row({"numtracks": 2, "crcs": packed})

    assert [(r.track_number, r.purpose, r.value) for r in record.checksums] == [
        (1, ChecksumPurpose.COPY, "12345678"),
        (1, ChecksumPurpose.TEST, "87654321"),
        (2, ChecksumPurpose.COPY, "00000000"),
        (2, ChecksumPurpose.TEST, "FFFFFFFF"),
    ]
    assert record.checksums[2].presence == ResultPresence.UNKNOWN
    assert all(
        r.origin == "eac" and r.coverage is None and r.run_id is None
        for r in record.checksums
    )
    assert (
        compare_checksums(record.checksums[0], record.checksums[1])
        == ChecksumComparison.NOT_COMPARABLE
    )
    assert any("historical" in note.message for note in notes)

    transported = decode_record(encode_record(record))

    assert transported.checksums == record.checksums

    library = Library(tmp_path / "library.sqlite")
    library.commit(library.preview([transported]))
    stored = library.get(library.list_discs()[0][0])

    assert stored.checksums == record.checksums
    assert library.commit(library.preview([record])).unchanged == 1

    # A newly computed zero is a real result, without the ambiguity
    # of an imported placeholder.
    own = ChecksumResult(
        1,
        ChecksumDefinition(ChecksumAlgorithm.CRC32),
        ChecksumPurpose.COPY,
        "00000000",
        "openaudiocopy",
        "run-3",
        PcmCoverage("0" * 64, 0, 588, complete=True),
    )
    changed = replace(stored, checksums=(*stored.checksums, own))
    library.update(changed, stored.content_hash)

    assert own in library.get(stored.identifier).checksums
    assert own.presence == ResultPresence.RECORDED


def test_malformed_crc_arrays_fail_and_absent_arrays_stay_absent() -> None:
    for text in ("00000", "!00000000000", "00000z000000", "000000"):
        with pytest.raises(ValueError):
            convert_row({"numtracks": 1, "crcs": text})

    assert convert_row({"numtracks": 1, "crcs": None})[0].checksums == ()

    result = ChecksumResult(
        2,
        ChecksumDefinition(ChecksumAlgorithm.CRC32),
        ChecksumPurpose.TEST,
        "00000001",
        "eac",
    )

    with pytest.raises(ValueError, match="missing track"):
        DiscRecord(tracks=(TrackRecord(1),), checksums=(result,))


@pytest.mark.parametrize("complete", [True, False, None])
def test_native_coverage_certainty_survives_storage_and_transport(
    tmp_path: Path, complete: bool | None
) -> None:
    checksum = ChecksumResult(
        track_number=1,
        definition=ChecksumDefinition(ChecksumAlgorithm.CRC32),
        purpose=ChecksumPurpose.TEST,
        value="12345678",
        origin="openaudiocopy",
        run_id="incomplete-test",
        coverage=PcmCoverage("0" * 64, 0, 588, complete=complete),
    )
    record = DiscRecord(tracks=(TrackRecord(1),), checksums=(checksum,))
    library = Library(tmp_path / "library.sqlite")
    library.commit(library.preview([record]))
    restored = library.get(library.list_discs()[0][0]).checksums[0]
    assert restored == checksum
    assert decode_record(encode_record(record)).checksums == (checksum,)

    expected = ChecksumComparison.NOT_COMPARABLE
    if complete is True:
        expected = ChecksumComparison.MATCH

    assert compare_checksums(restored, checksum) == expected


def test_missing_completeness_is_unknown_and_cannot_establish_a_match() -> None:
    coverage = PcmCoverage("0" * 64, 0, 588)
    assert coverage.complete is None

    historical = ChecksumResult(
        track_number=1,
        definition=ChecksumDefinition(ChecksumAlgorithm.CRC32),
        purpose=ChecksumPurpose.COPY,
        value="12345678",
        origin="openaudiocopy",
        run_id="legacy-copy",
        coverage=coverage,
    )
    payload = asdict(historical)
    serialized_coverage = payload["coverage"]
    assert serialized_coverage is not None
    del serialized_coverage["complete"]
    decoded = result_from_dict(payload)
    assert decoded.coverage is not None and decoded.coverage.complete is None

    confirmed = replace(
        historical,
        run_id="confirmed-copy",
        coverage=replace(coverage, complete=True),
    )
    for other in (decoded, confirmed):
        assert compare_checksums(decoded, other) == ChecksumComparison.NOT_COMPARABLE
        assert compare_checksums(other, decoded) == ChecksumComparison.NOT_COMPARABLE
