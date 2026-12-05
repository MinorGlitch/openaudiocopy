import hashlib
import json
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.scripted_drive import CachedBackend
from support.writing import identity, shifted_drive

from openaudiocopy.application.writing.calibration import (
    BurnedCalibrationDisc,
    CalibrationMeasurement,
    calibrated_offset,
    create_test_disc,
    is_offset_test_disc,
    load_test_disc,
    measure_test_disc,
    write_test_disc,
)
from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.core.writing.offset_test_disc import (
    DISC_ID,
    MARKER_BYTE,
    MARKER_SECTOR,
    SEARCH_SECTOR,
    SEARCH_SECTORS,
    TEST_SECTORS,
    MarkerSearch,
    offset_test_pcm,
    pattern_block,
    search_marker,
)
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.devices.writing.offsets import (
    WriterOffset,
    WriterOffsetOrigin,
    WriterOffsetStore,
    decode,
    encode,
)


def test_the_disc_is_eacs_offset_test_cd() -> None:
    # One track whose CDDB ID is EAC's "EAC Offset CD".
    layout = DiscLayout(
        "offset-test",
        (DiscTrack(1, SectorAddress(0), SectorAddress(TEST_SECTORS)),),
        SectorAddress(TEST_SECTORS),
    )
    assert cddb_id(layout) == DISC_ID == 0x0206C501
    assert is_offset_test_disc(layout)

    # EAC's generator, seeded with 555: 26 sectors of samples from 0 to 31.
    block = pattern_block()
    assert len(block) == 26 * 2352
    first = [12, 22, 24, 10, 4, 22, 0, 2, 28, 14, 23, 18, 1, 20, 27, 6]
    assert list(block[:32:2]) == first
    assert set(block[1::2]) == {0} and max(block[::2]) <= 31
    assert (
        hashlib.sha256(block).hexdigest()
        == "806c2cd9d0f6ed42e3140bc22d88bf596bf15e78f8998b5f3c19c41328d962b4"
    )

    # 156 silent sectors from the pregap: sectors 0 to 5 of the track.
    assert offset_test_pcm(0, 6 * 588) == bytes(6 * 2352)
    assert offset_test_pcm(6 * 588, 26 * 588) == block
    assert offset_test_pcm(32 * 588 + 7, 100) == block[28:428]
    # The marker sits in the block starting at sector 111,104 only.
    marker = offset_test_pcm(MARKER_SECTOR * 588 + MARKER_BYTE // 4, 9)
    assert list(marker[::2]) == list(range(32, 68, 2))
    later = offset_test_pcm((MARKER_SECTOR + 26) * 588 + MARKER_BYTE // 4, 9)
    assert later == block[5 * 2352 + MARKER_BYTE : 5 * 2352 + MARKER_BYTE + 36]


@pytest.mark.parametrize("offset", [-11000, -667, -6, 0, 6, 30, 667, 12000])
def test_eacs_search_finds_the_offset(offset: int) -> None:
    window = offset_test_pcm(SEARCH_SECTOR * 588 - offset, SEARCH_SECTORS * 588)
    assert search_marker(window) == MarkerSearch(offset=offset, confirmed=True)


def test_a_missing_marker_or_a_damaged_read_gives_no_offset() -> None:
    window = offset_test_pcm(SEARCH_SECTOR * 588, SEARCH_SECTORS * 588)
    assert search_marker(bytes(len(window))) == MarkerSearch(None, False)
    damaged = bytearray(window)
    damaged[100] ^= 1
    assert search_marker(bytes(damaged)) == MarkerSearch(0, False)
    with pytest.raises(ValueError, match="incomplete"):
        search_marker(window[:-4])


@pytest.mark.parametrize(
    "write_shift,read_correction", [(0, 0), (113, 6), (-47, -22), (0, -47)]
)
def test_measurement_separates_writer_from_reader_correction(
    burned: BurnedCalibrationDisc, write_shift: int, read_correction: int
) -> None:
    drive = shifted_drive(burned, write_shift + read_correction)
    measured = measure_test_disc(
        burned, drive, identity("Fixture reader"), read_correction, CancellationToken()
    )
    assert measured.combined_frames == write_shift + read_correction
    # As in EAC, a writer that puts the audio late has that positive write offset.
    assert measured.writer_frames == write_shift
    record = calibrated_offset(burned, measured)
    assert record.frames == write_shift
    assert record.origin == WriterOffsetOrigin.CALIBRATED


def test_unknown_reader_correction_cannot_be_saved_as_writer_correction(
    burned: BurnedCalibrationDisc,
) -> None:
    measured = measure_test_disc(
        burned,
        shifted_drive(burned, 119),
        identity("Fixture reader"),
        None,
        CancellationToken(),
    )
    assert measured.combined_frames == 119
    assert measured.writer_frames is None
    with pytest.raises(ValueError, match="reader's correction"):
        calibrated_offset(burned, measured)


def test_damaged_test_audio_does_not_establish_calibration(
    burned: BurnedCalibrationDisc,
) -> None:
    measured = measure_test_disc(
        burned,
        shifted_drive(burned, 119, damaged=True),
        identity("Fixture reader"),
        6,
        CancellationToken(),
    )
    assert measured.combined_frames is None
    with pytest.raises(ValueError, match="does not match"):
        calibrated_offset(burned, measured)


def test_cancelled_measurement_reads_nothing(
    burned: BurnedCalibrationDisc,
) -> None:
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        measure_test_disc(
            burned,
            shifted_drive(burned, 113),
            identity("Fixture reader"),
            0,
            token,
        )


def test_restart_receipt_and_older_test_discs(
    burned: BurnedCalibrationDisc,
) -> None:
    token = CancellationToken()
    loaded = load_test_disc(burned.test.receipt, token)
    assert loaded == burned
    # A receipt for OAC's earlier test disc, which EAC could not measure.
    document = json.loads(burned.test.receipt.read_text())
    document["pattern"] = 1
    burned.test.receipt.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="write a new one"):
        load_test_disc(burned.test.receipt, token)


def test_failed_or_unwritten_test_is_not_a_calibration_source(tmp_path: Path) -> None:
    token = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    test = create_test_disc(tmp_path / "tests", identity(), token)
    with pytest.raises(ValueError, match="not been written"):
        load_test_disc(test.receipt, token)
    with pytest.raises(ValueError, match="not simulated"):
        write_test_disc(
            service,
            test,
            backend.media,
            WriteOptions(simulate=True),
            token,
            lambda _: None,
        )
    backend.insert(CONDITIONS[2], token)
    with pytest.raises(ValueError):
        write_test_disc(
            service, test, backend.media, WriteOptions(), token, lambda _: None
        )
    with pytest.raises(ValueError, match="completed"):
        load_test_disc(test.receipt, token)


def test_receipt_failure_keeps_successful_burn_available_for_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder", write_shift=113, read_correction=6)
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    test = create_test_disc(tmp_path / "tests", identity(), token)

    def fail_receipt(*_args: object) -> None:
        raise OSError("simulated disk full")

    monkeypatch.setattr(
        "openaudiocopy.application.writing.calibration.save_test_receipt", fail_receipt
    )
    burned = write_test_disc(
        service, test, backend.media, WriteOptions(), token, lambda _: None
    )
    assert burned.result.written and not backend.media.blank
    assert any(
        "record could not be saved" in notice for notice in burned.result.warnings
    )
    measurement = measure_test_disc(
        burned, backend.load(backend.recorder.identifier, token), identity(), 6, token
    )
    assert calibrated_offset(burned, measurement).frames == 113
    # Only this live successful result is usable; the old receipt cannot claim it.
    with pytest.raises(ValueError, match="not been written"):
        load_test_disc(test.receipt, token)


def test_identity_changes_and_different_tests_cannot_redirect_calibration(
    burned: BurnedCalibrationDisc,
) -> None:
    reader = identity("Fixture reader")
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    assert drive.identity is not None
    replaced = replace(drive.identity, firmware="2")
    with pytest.raises(ValueError, match="identity changed"):
        measure_test_disc(burned, drive, replaced, 0, CancellationToken())
    measurement = CalibrationMeasurement(
        test_id="11" * 16,
        writer_identity=burned.test.writer_identity,
        reader_identity=reader,
        read_correction=0,
        search=MarkerSearch(offset=113, confirmed=True),
    )
    with pytest.raises(ValueError, match="different test"):
        calibrated_offset(burned, measurement)


def test_writer_settings_roundtrip_and_firmware_separation(
    burned: BurnedCalibrationDisc, tmp_path: Path
) -> None:
    measured = measure_test_disc(
        burned,
        shifted_drive(burned, 119),
        identity("Fixture reader"),
        6,
        CancellationToken(),
    )
    calibrated = calibrated_offset(burned, measured)
    store = WriterOffsetStore(tmp_path / "offsets")
    for record in (calibrated, WriterOffset(identity(), 0)):
        assert decode(encode(record)) == record
        path, data = store.prepare(record)
        store.save(record)
        assert path.read_bytes() == data
        assert store.load(identity()) == record
        assert store.load(replace(identity(), firmware="2")) is None
    with pytest.raises(ValueError, match="differs"):
        replace(calibrated, frames=44)


@pytest.mark.parametrize("write_shift,read_correction", [(113, 6), (-47, -22), (0, 0)])
def test_calibration_and_corrected_write_through_virtual_recorder(
    tmp_path: Path, write_shift: int, read_correction: int
) -> None:
    token = CancellationToken()
    backend = VirtualWriter(
        tmp_path / "recorder",
        write_shift=write_shift,
        read_correction=read_correction,
    )
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    recorder_identity = identity()
    test = create_test_disc(tmp_path / "tests", recorder_identity, token)
    burned = write_test_disc(
        service, test, backend.media, WriteOptions(), token, lambda _: None
    )
    drive = backend.load(backend.recorder.identifier, token)
    measured = measure_test_disc(
        burned, drive, recorder_identity, read_correction, token
    )
    assert measured.combined_frames == write_shift + read_correction
    # As in EAC, a writer that puts the audio late has that positive write offset.
    assert measured.writer_frames == write_shift
    saved = calibrated_offset(burned, measured)
    store = WriterOffsetStore(tmp_path / "settings")
    store.save(saved)
    assert store.load(recorder_identity) == saved

    # A later disc written with the measured correction reads back exactly.
    # Both ends have silence for the offset shift; the comparison still
    # covers every program-area frame.
    frames = 900 * 588
    source = tmp_path / "next-disc.wav"
    expected = (
        bytes(1000 * 4)
        + struct.pack("<hh", 1200, -2200) * (frames - 2000)
        + bytes(1000 * 4)
    )
    with wave.open(str(source), "wb") as audio:
        audio.setparams((2, 2, 44100, frames, "NONE", "not compressed"))
        audio.writeframes(expected)
    backend.insert(CONDITIONS[0], token)
    completed = service.write(
        open_files((source,), token),
        backend.media,
        WriteOptions(write_offset=saved.frames, overread=True),
        token,
        lambda _: None,
        read_correction=read_correction,
    )
    assert completed.written
    assert completed.verification_status == "Matched", completed.error
    assert completed.verification is not None
    assert completed.verification.missing_frames == 0
