"""Exercise the installed payload offline, with all state in a temporary folder."""

import json
import os
import sys
import tempfile
import traceback
from pathlib import Path


def check_payload(root: Path) -> None:
    from importlib.metadata import distributions

    from openaudiocopy.application.extraction import extract
    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.core.jobs.model import JobPhase
    from openaudiocopy.core.models.encoding import (
        AlacSettings,
        Mp3Settings,
        OpusSettings,
        OutputPreset,
    )
    from openaudiocopy.core.models.verification import VerificationStatus
    from openaudiocopy.core.planning.plan import make_plan
    from openaudiocopy.demo.catalog import ALBUMS, Scenario
    from openaudiocopy.demo.workspace import open_workspace
    from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
    from openaudiocopy.external.resources import FetchMode
    from openaudiocopy.importing.database import _run_reader, prepare_database

    if sys.platform == "darwin":
        from openaudiocopy_optical import MacOSDrive

        assert callable(MacOSDrive)

    # Frozen releases must not include local installation URLs from the build host.
    for package in distributions():
        assert package.read_text("direct_url.json") is None, package.metadata["Name"]

    # Load every album's frozen service responses and artwork, without the network.
    for album in ALBUMS:
        workspace = open_workspace(root / album.key, album, Scenario.CLEAN)
        assert workspace.record.artwork

    workspace = open_workspace(root / "quick", ALBUMS[1], Scenario.CLEAN)
    plan = make_plan(
        workspace.drive.info,
        workspace.drive.layout,
        [1],
        {},
        root,
        encodings=(
            OutputPreset(),
            OutputPreset(identifier="mp3", name="MP3", settings=Mp3Settings()),
            OutputPreset(identifier="alac", name="ALAC", settings=AlacSettings()),
            OutputPreset(identifier="opus", name="Opus", settings=OpusSettings()),
        ),
    )
    result = extract(
        plan,
        workspace.drive,
        CancellationToken(),
        lambda event: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].accuraterip.status == VerificationStatus.VERIFIED
    assert {output.path.suffix for output in result.outputs} == {
        ".flac",
        ".mp3",
        ".m4a",
        ".opus",
    }
    assert all(output.path.is_file() for output in result.outputs)

    from openaudiocopy.application.writing.project import open_files
    from openaudiocopy.application.writing.service import WritingService
    from openaudiocopy.core.writing.devices import WriteOptions

    writer = workspace.writer
    writing = WritingService(writer, writer.root / "jobs", writer.load, writer.reserve)
    token = CancellationToken()
    source = next(
        output.path for output in result.outputs if output.path.suffix == ".flac"
    )
    written = writing.write(
        open_files((source,), token),
        writer.media,
        WriteOptions(),
        token,
        lambda _: None,
    )
    assert written.written and written.verification_status == "Matched", written.error

    # Exercise the bundled resampler as well as importing its Python wrapper.
    from openaudiocopy.application.editor.opening import (
        ConversionOffer,
        convert_document,
        prepare_open,
    )
    from openaudiocopy.demo.editor import write_import_example

    token = CancellationToken()
    import_source = write_import_example(root / "import example.wav", token)
    offer = prepare_open(import_source, token)
    assert isinstance(offer, ConversionOffer)
    document = convert_document(offer, token, working_directory=root)
    assert document.snapshot.frames == 88200 and document.modified
    del document

    # A rejected file alone is insufficient: prove that the child wrote its result.
    source = root / "malformed.sdf"
    source.write_bytes(bytes(4096))
    worker = root / "worker"
    worker.mkdir()
    try:
        _run_reader(source, worker, CancellationToken())
    except ValueError:
        assert (worker / "error.txt").read_text(encoding="utf-8") == (
            "Only SQLCE 3.5 databases are supported"
        )
    else:
        raise AssertionError("The SQLCE worker accepted a malformed database")

    try:
        prepare_database(source)
    except ValueError:
        pass
    else:
        raise AssertionError("The import service accepted a malformed database")

    from PySide6.QtWidgets import QApplication

    from openaudiocopy.notices import application_license, third_party_notices
    from openaudiocopy.preferences import Preferences
    from openaudiocopy.ui.icons import icon
    from openaudiocopy.ui.main_window import MainWindow

    assert "GNU" in application_license().text
    notices = third_party_notices()
    assert notices
    assert any(notice.title == "Python" for notice in notices)
    assert not any("not installed" in notice.text for notice in notices)
    assert not any("missing or cannot be read" in notice.text for notice in notices)
    app = QApplication([])
    app.setApplicationName("OpenAudioCopy packaging check")
    window = MainWindow(
        settings=Preferences(root / "current.cfg"),
        library_path=root / "ui-library.sqlite3",
    )
    assert not icon("openaudiocopy").isNull()
    window.controller.load_demo()
    window.show()
    app.processEvents()
    window.close()
    app.processEvents()

    check_qt_devices()


def check_qt_devices() -> None:
    """Playback, recording and label printing work with the Qt parts packaged.

    The bundles leave out Qt's media backends, so QtMultimedia offers only its
    device list and raw PCM input and output, which is all the program uses.
    A build machine without audio hardware lists no devices.
    """
    from PySide6.QtMultimedia import (
        QAudioFormat,
        QAudioSink,
        QAudioSource,
        QMediaDevices,
    )
    from PySide6.QtPrintSupport import QPrinter

    audio = QAudioFormat()
    audio.setSampleRate(44100)
    audio.setChannelCount(2)
    audio.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    QMediaDevices.audioOutputs()
    QMediaDevices.audioInputs()
    QAudioSink(QMediaDevices.defaultAudioOutput(), audio)
    QAudioSource(QMediaDevices.defaultAudioInput(), audio)

    printer = QPrinter()
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)


def main() -> int:
    report = Path(sys.argv[2])
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["OPENAUDIOCOPY_VIRTUAL_FAST"] = "1"

    try:
        with tempfile.TemporaryDirectory(prefix="openaudiocopy-smoke-") as temporary:
            check_payload(Path(temporary))
    except Exception:
        report.write_text(
            json.dumps({"ok": False, "error": traceback.format_exc()}),
            encoding="utf-8",
        )
        return 1

    report.write_text(json.dumps({"ok": True}), encoding="utf-8")
    return 0
