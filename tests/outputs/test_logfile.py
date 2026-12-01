"""Extraction-log byte conventions, atomic append and explicit UI choices."""

from collections.abc import Callable
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.jobs.model import JobPhase, JobResult, TrackStatus
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import VirtualDrive, _VirtualSession
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter, encode_flac
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.outputs import logfile
from openaudiocopy.outputs.logfile import (
    extend_report,
    read_report,
    report_bytes,
    save_report,
)
from openaudiocopy.outputs.report import result_text
from openaudiocopy.outputs.report_header import header_lines
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


def test_saved_report_uses_utf16le_bom_crlf_and_display_uses_lf(tmp_path: Path) -> None:
    path = tmp_path / "report.log"
    save_report(path, "OpenAudioCopy\nBjörk / Jóga\r\n終わり\r", overwrite=False)
    expected = "OpenAudioCopy\r\nBjörk / Jóga\r\n終わり\r\n"
    assert path.read_bytes() == b"\xff\xfe" + expected.encode("utf-16-le")
    assert read_report(path) == "OpenAudioCopy\nBjörk / Jóga\n終わり\n"


@pytest.mark.parametrize("initial", [None, b""])
def test_append_to_missing_or_empty_file_writes_one_new_report(
    tmp_path: Path, initial: bytes | None
) -> None:
    path = tmp_path / "report.log"
    if initial is not None:
        path.write_bytes(initial)
    save_report(path, "OpenAudioCopy\nFirst report\n", overwrite=False, append=True)
    assert path.read_bytes() == report_bytes("OpenAudioCopy\nFirst report\n")


def test_append_preserves_original_bytes_and_uses_eac_separator(tmp_path: Path) -> None:
    path = tmp_path / "report.log"
    original = report_bytes("Exact Audio Copy\nOriginal read results\n")
    path.write_bytes(original)
    save_report(path, "OpenAudioCopy\nSecond report\n", overwrite=False, append=True)

    expected_append = ("\r\n" + "-" * 60 + "\r\n\r\n").encode("utf-16-le")
    expected_append += "OpenAudioCopy\r\nSecond report\r\n".encode("utf-16-le")
    assert path.read_bytes() == original + expected_append


@pytest.mark.parametrize(
    "original",
    [b"UTF-8 log\n", b"\xfe\xff\x00A", b"\xff\xfeX", b"\xff\xfe\x00\xd8"],
)
def test_invalid_existing_encoding_is_rejected_without_touching_it(
    tmp_path: Path, original: bytes
) -> None:
    path = tmp_path / "report.log"
    path.write_bytes(original)
    with pytest.raises(ValueError, match="UTF-16LE"):
        save_report(path, "New report", overwrite=False, append=True)
    assert path.read_bytes() == original
    assert tuple(tmp_path.iterdir()) == (path,)


@pytest.mark.parametrize("append", [False, True])
def test_failed_publication_preserves_existing_log_and_removes_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, append: bool
) -> None:
    path = tmp_path / "report.log"
    original = report_bytes("Original read results\n")
    path.write_bytes(original)

    def fail_replace(_source: Path, _target: Path) -> Path:
        raise OSError("Synthetic publication failure")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="Synthetic publication failure"):
        save_report(path, "New report", overwrite=not append, append=append)
    assert path.read_bytes() == original
    assert tuple(tmp_path.iterdir()) == (path,)


def test_create_refuses_an_existing_log(tmp_path: Path) -> None:
    path = tmp_path / "report.log"
    original = report_bytes("Original read results\n")
    path.write_bytes(original)
    with pytest.raises(FileExistsError):
        save_report(path, "New report", overwrite=False)
    assert path.read_bytes() == original
    assert tuple(tmp_path.iterdir()) == (path,)


def test_append_refuses_a_concurrent_log_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "report.log"
    path.write_bytes(report_bytes("Original read results\n"))
    external = report_bytes("Another writer's complete report\n")
    sync = logfile.os.fsync

    def change_during_save(descriptor: int) -> None:
        sync(descriptor)
        path.write_bytes(external)

    monkeypatch.setattr(logfile.os, "fsync", change_during_save)
    with pytest.raises(OSError, match="changed before append"):
        save_report(path, "Our report", overwrite=False, append=True)
    assert path.read_bytes() == external
    assert tuple(tmp_path.iterdir()) == (path,)


def test_repair_extension_preserves_the_entire_original_byte_prefix() -> None:
    original = report_bytes("Original Test CRC 12345678\nCopy aborted\n")
    extended = extend_report(original, "\nCTDB repair\nOriginal reads preserved.\n")
    assert extended == original + (
        "\r\nCTDB repair\r\nOriginal reads preserved.\r\n"
    ).encode("utf-16-le")


@pytest.mark.parametrize("append", [True, False, None])
def test_save_log_honors_append_replace_and_cancel(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    append: bool | None,
) -> None:
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.engine_extraction.result_text",
        lambda _result: "New report\n",
    )
    dialog = EngineResultsDialog(
        JobResult("test-log", JobPhase.COMPLETED, True, (), None)
    )
    qtbot.addWidget(dialog)
    path = tmp_path / "report.log"
    original = report_bytes("Original report\n")
    path.write_bytes(original)
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.engine_extraction.QFileDialog.getSaveFileName",
        lambda *_args, **_kwargs: (str(path), ""),
    )
    monkeypatch.setattr(dialog, "_existing_log_action", lambda _path: append)
    dialog.choose_log_file()

    if append is None:
        assert path.read_bytes() == original
    elif append:
        assert path.read_bytes() == extend_report(
            original, "New report\n", separate=True
        )
    else:
        assert path.read_bytes() == report_bytes("New report\n")


def test_append_error_uses_normal_ui_error_message(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = EngineResultsDialog(
        JobResult("test-log", JobPhase.COMPLETED, True, (), None)
    )
    qtbot.addWidget(dialog)
    path = tmp_path / "report.log"
    path.write_bytes(b"Some unrelated UTF-8 text\n")
    warnings: list[str] = []
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.engine_extraction.QFileDialog.getSaveFileName",
        lambda *_args, **_kwargs: (str(path), ""),
    )
    monkeypatch.setattr(dialog, "_existing_log_action", lambda _path: True)
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.engine_extraction.QMessageBox.warning",
        lambda _parent, _title, text: warnings.append(text),
    )
    dialog.choose_log_file()
    assert len(warnings) == 1 and "UTF-16LE" in warnings[0]
    assert path.read_bytes() == b"Some unrelated UTF-8 text\n"


@pytest.mark.parametrize(
    "mode", [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.INDICES]
)
@pytest.mark.parametrize("keep_wave", [False, True])
def test_one_failed_output_preset_cannot_be_reported_as_copy_ok(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: OutputMode,
    keep_wave: bool,
) -> None:
    def encode(
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> None:
        if preset.identifier == "fails":
            raise EncoderError("One requested preset failed")
        encode_flac(
            source, destination, expected, tags, preset, identity, cancel, progress
        )

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(encode))
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=mode,
        encodings=(OutputPreset(), OutputPreset(identifier="fails")),
        keep_wave=keep_wave,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.FAILED
    assert result.outputs and all(output.checked for output in result.outputs)
    assert all(output.preset in ("flac", None) for output in result.outputs)
    assert all(track.status == TrackStatus.FAILED for track in result.tracks)
    assert any(outcome.status == "Failed" for outcome in result.encodings)
    text = result_text(result)
    assert "Copy OK" not in text


@pytest.mark.parametrize(
    "operation,mode,supported,expected",
    [
        (ExtractionOperation.TEST, ReadMode.SEQUENTIAL, True, True),
        (ExtractionOperation.TEST_COPY, ReadMode.SEQUENTIAL, True, True),
        (ExtractionOperation.COPY, ReadMode.SEQUENTIAL, True, False),
        (ExtractionOperation.TEST_COPY, ReadMode.SEQUENTIAL, False, False),
        (ExtractionOperation.COPY, ReadMode.SECURE, True, True),
        (ExtractionOperation.COPY, ReadMode.SECURE, False, False),
    ],
)
def test_header_records_effective_cache_bypass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: ExtractionOperation,
    mode: ReadMode,
    supported: bool,
    expected: bool,
) -> None:
    original = _VirtualSession.read
    bypasses: list[bool] = []

    def read(
        session: _VirtualSession,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        bypasses.append(bypass_cache)
        return original(session, start, count, cancel, bypass_cache=bypass_cache, c2=c2)

    monkeypatch.setattr(_VirtualSession, "read", read)
    source = image_drive()
    drive = VirtualDrive(source.layout, source._source, supports_cache_bypass=supported)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=False, read_mode=mode),
        operation=operation,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED
    assert bypasses and set(bypasses) == {expected}
    fields = {
        label.strip(): value.strip()
        for line in header_lines(result)
        if ":" in line
        for label, value in [line.split(":", 1)]
    }
    if mode == ReadMode.SECURE:
        assert fields["Defeat audio cache"] == ("Yes" if expected else "No")
    else:
        assert "Defeat audio cache" not in fields
