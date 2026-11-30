import hashlib
import json
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from hardware.cache_fakes import CachedBackend

from openaudiocopy.application.writing.calibration import (
    BurnedCalibrationDisc,
    CalibrationMeasurement,
    calibrated_offset,
    create_test_disc,
    load_test_disc,
    measure_test_disc,
    write_test_disc,
)
from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.writing.calibration import (
    SEARCH_FRAMES,
    TEST_FRAMES,
    TEST_SECTORS,
    WINDOW_FRAMES,
    WINDOW_STARTS,
    WindowMatch,
    combined_offset,
    match_window,
    pattern_pcm,
)
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.devices.writing.offsets import (
    WriterOffset,
    WriterOffsetOrigin,
    WriterOffsetStore,
    decode,
    encode,
)


def identity(model: str = "Fixture writer") -> HardwareIdentity:
    return HardwareIdentity(model, "1", "virtual", "tests")


@pytest.fixture
def burned(tmp_path: Path) -> BurnedCalibrationDisc:
    token = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    test = create_test_disc(tmp_path / "tests", identity(), token)
    result = write_test_disc(
        service,
        test,
        backend.media,
        WriteOptions(write_offset=813, verify=True),
        token,
        lambda _: None,
    )
    assert result.result.written
    assert result.result.verification_status == "Not requested"
    assert result.result.report is not None
    report = json.loads(result.result.report.read_text())
    assert report["options"]["write_offset"] == 0
    assert report["options"]["verify"] is False
    return result


def test_pattern_is_addressed_quiet_and_matches_independent_hash_blocks() -> None:
    test_id = "b4" * 16
    seed = b"OpenAudioCopy writer calibration 1\0" + bytes.fromhex(test_id)
    raw = hashlib.shake_256(seed + bytes(8)).digest(4096)
    reference = b"".join(
        struct.pack("<h", sample[0] // 32) for sample in struct.iter_unpack("<h", raw)
    )
    assert pattern_pcm(test_id, 0, 1024) == reference
    whole = pattern_pcm(test_id, 1000, 4000)
    chunks = b"".join(
        pattern_pcm(test_id, first, 100) for first in range(1000, 5000, 100)
    )
    assert whole == chunks
    assert max(abs(v[0]) for v in struct.iter_unpack("<h", whole)) <= 1024
    assert whole != pattern_pcm("a5" * 16, 1000, 4000)


@pytest.mark.parametrize("shift", [-SEARCH_FRAMES, -47, 0, 113, SEARCH_FRAMES])
def test_bounded_match_includes_both_limits(shift: int) -> None:
    test_id = "43" * 16
    start = WINDOW_STARTS[0]
    observed = pattern_pcm(
        test_id,
        start - SEARCH_FRAMES - shift,
        WINDOW_FRAMES + 2 * SEARCH_FRAMES,
    )
    assert match_window(test_id, start, observed).shifts == (shift,)


def test_missing_duplicate_and_disagreeing_windows_are_inconclusive() -> None:
    test_id = "43" * 16
    start = WINDOW_STARTS[0]
    window = pattern_pcm(test_id, start, WINDOW_FRAMES)
    duplicated = bytearray((WINDOW_FRAMES + 2 * SEARCH_FRAMES) * 4)
    duplicated[0 : len(window)] = window
    duplicated[-len(window) :] = window
    assert len(match_window(test_id, start, bytes(duplicated)).shifts) == 2
    assert not match_window(test_id, start, bytes(len(duplicated))).shifts
    assert combined_offset((WindowMatch(start, (47,)),)) is None
    assert (
        combined_offset(
            tuple(
                WindowMatch(position, (shift,))
                for position, shift in zip(WINDOW_STARTS, (1, 1, 2), strict=True)
            )
        )
        is None
    )


def shifted_drive(
    burned: BurnedCalibrationDisc,
    shift: int,
    *,
    damaged: bool = False,
) -> VirtualDrive:
    with wave.open(str(burned.test.project.sources[0].audio.path), "rb") as source:
        original = source.readframes(TEST_FRAMES)
    if shift >= 0:
        pcm = (bytes(shift * 4) + original)[: len(original)]
    else:
        pcm = original[-shift * 4 :] + bytes(-shift * 4)
    if damaged:
        changed = bytearray(pcm)
        for start in WINDOW_STARTS:
            changed[(start + shift) * 4] ^= 0x7F
        pcm = bytes(changed)
    layout = DiscLayout(
        "written-test",
        (DiscTrack(1, SectorAddress(0), SectorAddress(TEST_SECTORS)),),
        SectorAddress(TEST_SECTORS),
    )
    return VirtualDrive(layout, MemoryPcm(pcm), identifier="virtual:reader")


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
    assert measured.writer_frames == -write_shift
    record = calibrated_offset(burned, measured)
    assert record.frames == -write_shift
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
    with pytest.raises(ValueError, match="consistent"):
        calibrated_offset(burned, measured)


def test_cancelled_measurement_does_not_publish_partial_windows(
    burned: BurnedCalibrationDisc,
) -> None:
    token = CancellationToken()
    with pytest.raises(JobCancelled):
        measure_test_disc(
            burned,
            shifted_drive(burned, 113),
            identity("Fixture reader"),
            0,
            token,
            lambda *_: token.cancel(),
        )


def test_restart_receipt_and_changed_test_rejection(
    burned: BurnedCalibrationDisc,
) -> None:
    token = CancellationToken()
    loaded = load_test_disc(burned.test.receipt, token)
    assert loaded == burned
    path = loaded.test.project.sources[0].audio.path
    with path.open("r+b") as stream:
        stream.seek(100)
        stream.write(b"changed")
    with pytest.raises(ValueError, match="changed"):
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
    assert calibrated_offset(burned, measurement).frames == -113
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
        windows=tuple(WindowMatch(start, (113,)) for start in WINDOW_STARTS),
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
    assert measured.writer_frames == -write_shift
    saved = calibrated_offset(burned, measured)
    store = WriterOffsetStore(tmp_path / "settings")
    store.save(saved)
    assert store.load(recorder_identity) == saved

    # Both ends have enough authored silence for the finite disc's offset shift.
    # The comparison still covers every program-area frame, including those ends.
    source = tmp_path / "next-disc.wav"
    expected = (
        bytes(1000 * 4)
        + struct.pack("<hh", 1200, -2200) * (TEST_FRAMES - 2000)
        + bytes(1000 * 4)
    )
    with wave.open(str(source), "wb") as audio:
        audio.setparams((2, 2, 44100, TEST_FRAMES, "NONE", "not compressed"))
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
