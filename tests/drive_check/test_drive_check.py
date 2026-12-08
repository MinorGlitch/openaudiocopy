"""The Drive Check on the virtual drive and a scripted drive, never real hardware."""

import json
import tempfile
from pathlib import Path

import pytest
from openaudiocopy_drive_check.app import parse_arguments
from openaudiocopy_drive_check.checks import ALL_TESTS, reading
from openaudiocopy_drive_check.checks.speed import speed_to_restore
from openaudiocopy_drive_check.context import CheckContext
from openaudiocopy_drive_check.execution import run_test
from openaudiocopy_drive_check.model import (
    DriveTest,
    DriveTestRun,
    Group,
    Outcome,
    Safety,
    Status,
)
from openaudiocopy_drive_check.report import PathScrubber
from openaudiocopy_drive_check.window import STATUS, VIRTUAL, DriveCheckWindow
from pytestqt.qtbot import QtBot
from support.scripted_drive import ScriptedBackend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.drive_speed import DriveSpeed
from openaudiocopy.demo.workspace import DemoWorkspace
from openaudiocopy.devices.hardware.interfaces import DeviceListing, HardwareConnection
from openaudiocopy.devices.hardware.service import HardwareService

# Results a read-only test may give on the virtual drive's clean short disc:
# it works, the virtual drive lacks the feature, or it needs what is off.
SENSIBLE = (Status.PASSED, Status.NOT_SUPPORTED, Status.SKIPPED)


def ready(window: DriveCheckWindow) -> bool:
    return window.context is not None and not window.busy and window.current is None


def open_window(
    qtbot: QtBot,
    *,
    hardware: HardwareService | None = None,
    tests: tuple[DriveTest, ...] = ALL_TESTS,
    start_virtual: bool = False,
) -> DriveCheckWindow:
    window = DriveCheckWindow(
        hardware=hardware, tests=tests, start_virtual=start_virtual
    )
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: ready(window), timeout=30_000)
    return window


def workspace_of(window: DriveCheckWindow) -> DemoWorkspace:
    assert window.context is not None and window.context.workspace is not None
    return window.context.workspace


def run_and_wait(qtbot: QtBot, window: DriveCheckWindow, *keys: str) -> None:
    window.run_tests([test for test in window.tests if test.key in keys])
    qtbot.waitUntil(lambda: ready(window), timeout=120_000)


def test_window_opens_with_every_test_in_its_group(qtbot: QtBot) -> None:
    window = open_window(qtbot, start_virtual=True)

    assert window.drives.currentData() == VIRTUAL
    groups = []
    for index in range(window.matrix.topLevelItemCount()):
        item = window.matrix.topLevelItem(index)
        assert item is not None
        groups.append(item.text(0))
    assert groups == [group.value for group in Group]
    assert set(window.items) == {test.key for test in ALL_TESTS}
    assert all(window.status(test.key) == Status.NOT_RUN for test in ALL_TESTS)
    assert "Virtual CD drive" in window.drive_info.text()
    assert "6 audio tracks" in window.drive_info.text()

    changing = {test.key for test in ALL_TESTS if not test.safe}
    assert {
        "read-density",
        "read-vendor",
        "autodetect-all",
        "detect-features",
        "selectable-speeds",
        "change-speed",
        "lock-tray",
        "eject",
        "close-tray",
        "capacity-test",
        "simulated-write",
        "quick-erase",
        "burn-offset-test-cd",
    } <= changing
    assert all(test.confirmation for test in ALL_TESTS if not test.safe)


def test_safe_tests_pass_or_say_why_on_the_virtual_drive(qtbot: QtBot) -> None:
    window = open_window(qtbot, start_virtual=True)

    window.run_safe_tests()
    qtbot.waitUntil(lambda: ready(window), timeout=240_000)

    statuses = {test.key: window.status(test.key) for test in ALL_TESTS}
    for test in ALL_TESTS:
        if test.safe:
            record = window.records[test.key]
            assert record.outcome.status in SENSIBLE, (test.key, record.outcome)
            assert record.seconds is not None
        else:
            assert statuses[test.key] == Status.NOT_RUN, test.key

    for key in (
        "discover",
        "identity",
        "load-disc",
        "read-sectors",
        "secure-extraction",
        "read-method-mmc-1",
        "read-method-read-10",
        "before-zero",
        "subchannel",
        "hidden-audio",
        "detect-gaps",
        "cd-text",
        "disc-codes",
        "current-speed",
        "read-c2",
        "examine-c2",
        "inspect-recorder",
    ):
        assert statuses[key] == Status.PASSED, (key, window.records[key].outcome)
    # The short disc has no track long enough for Autodetect's probe.
    assert statuses["autodetect-standard"] == Status.NOT_SUPPORTED
    # Online lookups are off.
    for key in ("published-offset", "accuraterip-lookup", "ctdb-lookup"):
        assert statuses[key] == Status.SKIPPED
    backend = workspace_of(window).backend
    assert backend.tray_commands == []
    assert backend.speed_requests == []


def test_online_lookups_use_the_virtual_services(qtbot: QtBot) -> None:
    window = open_window(qtbot, start_virtual=True)
    window.online.setChecked(True)

    run_and_wait(qtbot, window, "accuraterip-lookup", "ctdb-lookup", "detect-offset")

    assert window.status("accuraterip-lookup") == Status.PASSED
    assert window.status("ctdb-lookup") == Status.PASSED
    assert window.status("detect-offset") == Status.PASSED


@pytest.mark.parametrize(
    "key", ["eject", "change-speed", "read-density", "quick-erase"]
)
def test_declined_confirmation_sends_nothing(qtbot: QtBot, key: str) -> None:
    window = open_window(qtbot, start_virtual=True)
    asked: list[str] = []

    def decline(test: DriveTest) -> bool:
        asked.append(test.key)
        return False

    window.confirm = decline
    workspace = workspace_of(window)
    erased_generation = workspace.writer.media.generation

    window.run_buttons[key].click()
    qtbot.waitUntil(lambda: ready(window), timeout=10_000)

    assert asked == [key]
    assert window.status(key) == Status.SKIPPED
    assert window.records[key].outcome.detail == "Not confirmed"
    assert workspace.backend.tray_commands == []
    assert workspace.backend.speed_requests == []
    assert workspace.backend.method_requests == []
    assert workspace.writer.media.generation == erased_generation


def test_confirmed_eject_opens_the_tray(qtbot: QtBot) -> None:
    window = open_window(qtbot, start_virtual=True)
    window.confirm = lambda _test: True

    run_and_wait(qtbot, window, "eject")

    assert window.status("eject") == Status.PASSED
    workspace = workspace_of(window)
    assert workspace.backend.tray_commands == ["eject"]
    assert window.context is not None and window.context.drive is None

    run_and_wait(qtbot, window, "read-sectors")
    assert window.status("read-sectors") == Status.SKIPPED

    run_and_wait(qtbot, window, "close-tray")
    assert window.status("close-tray") == Status.PASSED
    assert "6 audio tracks" in window.drive_info.text()


def test_cancel_stops_the_running_test_and_the_queue(qtbot: QtBot) -> None:
    started: list[bool] = []

    def wait_for_cancel(_context: CheckContext, cancel: CancellationToken) -> Outcome:
        started.append(True)
        cancel.wait(60)
        return Outcome(Status.PASSED, "Not cancelled")

    def never(_context: CheckContext, _cancel: CancellationToken) -> Outcome:
        raise AssertionError("A queued test ran after Cancel")

    tests = (
        DriveTest(
            "slow", Group.READING, "Slow", "Waits to be cancelled", wait_for_cancel
        ),
        DriveTest("queued", Group.READING, "Queued", "Runs after the slow test", never),
    )
    window = open_window(qtbot, start_virtual=True, tests=tests)

    window.run_safe_tests()
    qtbot.waitUntil(lambda: bool(started) and window.busy, timeout=10_000)
    assert window.status("slow") == Status.RUNNING
    assert window.cancel_button.isEnabled()
    window.cancel_button.click()
    qtbot.waitUntil(lambda: ready(window), timeout=10_000)

    assert window.status("slow") == Status.CANCELLED
    assert (window.records["slow"].seconds or 0) < 30
    assert window.status("queued") == Status.NOT_RUN


def test_a_cancelled_token_stops_a_drive_test(tmp_path: Path) -> None:
    backend = ScriptedBackend()
    context = CheckContext(HardwareService(backend), backend.info.identifier, tmp_path)
    cancel = CancellationToken()
    cancel.cancel()

    test = next(test for test in reading.TESTS if test.key == "secure-extraction")
    record = run_test(test, context, cancel)

    assert record.outcome.status == Status.CANCELLED
    assert backend.reads == 0


def test_a_minimal_drive_path_reports_what_it_lacks(qtbot: QtBot) -> None:
    backend = ScriptedBackend()
    window = open_window(qtbot, hardware=HardwareService(backend))
    assert window.drives.currentData() == backend.info.identifier

    run_and_wait(
        qtbot,
        window,
        "identity",
        "load-disc",
        "read-sectors",
        "read-method-mmc-2",
        "cd-text",
        "disc-codes",
        "current-speed",
        "subchannel",
        "hidden-audio",
        "past-lead-out",
    )

    assert window.status("load-disc") == Status.PASSED
    assert window.status("read-sectors") == Status.PASSED
    for key in (
        "identity",
        "read-method-mmc-2",
        "cd-text",
        "disc-codes",
        "current-speed",
        "subchannel",
        "hidden-audio",
        "past-lead-out",
    ):
        assert window.status(key) == Status.NOT_SUPPORTED, key


def test_export_writes_markdown_and_json_without_home_paths(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = open_window(qtbot, start_virtual=True)
    run_and_wait(qtbot, window, "identity", "load-disc", "secure-extraction")
    window.log(f"Saved a file in {Path.home() / 'Music' / 'rip.flac'}")
    window.log(f"Scratch folder {Path(tempfile.gettempdir()) / 'oac-drive-check-x'}")

    markdown_path, json_path = window.export_report(tmp_path / "check-report.md")

    assert markdown_path == tmp_path / "check-report.md"
    assert json_path == tmp_path / "check-report.json"
    markdown = markdown_path.read_text(encoding="utf-8")
    report = json.loads(json_path.read_text(encoding="utf-8"))
    # The parsed JSON, since JSON text doubles each Windows backslash.
    for text in (markdown, "\n".join(report["log"])):
        assert str(Path.home()) not in text
        assert tempfile.gettempdir() not in text
        assert "~/Music/rip.flac" in text.replace("\\", "/")
    raw = json_path.read_text(encoding="utf-8")
    for folder in (str(Path.home()), tempfile.gettempdir()):
        assert json.dumps(folder)[1:-1] not in raw
    assert "| Reading | Secure extraction of one track | Read-only | Passed |" in (
        markdown
    )
    assert report["system"]["platform"]
    assert report["drive"]["identity"]["model"] == "OpenAudioCopy Virtual CD"
    assert report["drive"]["toc"]["lead_out"] == 6825
    tests = {test["key"]: test for test in report["tests"]}
    assert tests["load-disc"]["status"] == "Passed"
    assert tests["eject"]["status"] == "Not run"
    assert tests["eject"]["safety"] == Safety.CHANGES_DRIVE.value


def test_scrubber_removes_user_folders_on_each_platform() -> None:
    scrubber = PathScrubber(home=Path("/home/alice"), temp=Path("/tmp"), user="alice")

    assert scrubber.text("/home/alice/Music/a.flac") == "~/Music/a.flac"
    assert scrubber.text("/tmp/oac-drive-check-1/x") == "<temp>/oac-drive-check-1/x"
    assert scrubber.text(r"C:\Users\alice\Music") == r"C:\Users\<user>\Music"
    assert scrubber.text("/Users/Alice/Desktop") == "/Users/<user>/Desktop"
    # The account name elsewhere than a path component stays.
    assert scrubber.text("Track by alice") == "Track by alice"
    assert scrubber.value({"/home/alice": ["/home/alice/x", 3, None]}) == {
        "~": ["~/x", 3, None]
    }


def test_command_line_selects_the_virtual_drive() -> None:
    options = parse_arguments(
        ["--virtual", "--virtual-album", "horizons", "--virtual-condition", "cached"]
    )

    assert options.virtual
    assert options.virtual_album == "horizons"
    assert options.virtual_condition == "cached"


def test_a_hardware_start_offers_no_virtual_drive(qtbot: QtBot) -> None:
    window = DriveCheckWindow(hardware=HardwareService(NoDrives()))
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: "No drive found" in window.drive_info.text())

    assert window.drives.findData(VIRTUAL) < 0
    assert not window.virtual_row.isVisible()
    assert window.context is None


class NoDrives:
    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        return ()

    def connect(self, identifier: str, cancel: CancellationToken) -> HardwareConnection:
        raise AssertionError("No drive is connected in this test")


def test_a_secure_rip_without_read_features_is_skipped(tmp_path: Path) -> None:
    backend = ScriptedBackend()
    context = CheckContext(HardwareService(backend), backend.info.identifier, tmp_path)

    test = next(test for test in reading.TESTS if test.key == "secure-extraction")
    record = run_test(test, context, CancellationToken())

    assert record.outcome.status == Status.SKIPPED
    assert "Detect Read Features" in record.outcome.detail


def test_a_secure_rip_asks_for_detection_first_and_skips_without_it(
    qtbot: QtBot,
) -> None:
    backend = ScriptedBackend()
    window = open_window(qtbot, hardware=HardwareService(backend))
    asked: list[str] = []

    def decline(test: DriveTest) -> bool:
        asked.append(test.key)
        return False

    window.confirm = decline
    run_and_wait(qtbot, window, "secure-extraction")

    assert asked == ["detect-features"]
    assert window.status("detect-features") == Status.SKIPPED
    record = window.records["secure-extraction"]
    assert record.outcome.status == Status.SKIPPED
    assert record.outcome.detail == "Run Detect Read Features first"


def test_skip_stops_the_running_test_and_the_queue_goes_on(qtbot: QtBot) -> None:
    started: list[bool] = []

    def wait_for_skip(_context: CheckContext, cancel: CancellationToken) -> Outcome:
        started.append(True)
        cancel.wait(60)
        return Outcome(Status.PASSED, "Not skipped")

    def quick(_context: CheckContext, _cancel: CancellationToken) -> Outcome:
        return Outcome(Status.PASSED, "Ran after the skipped test")

    tests = (
        DriveTest("slow", Group.READING, "Slow", "Waits to be skipped", wait_for_skip),
        DriveTest("queued", Group.READING, "Queued", "Runs after the slow test", quick),
    )
    window = open_window(qtbot, start_virtual=True, tests=tests)

    window.run_safe_tests()
    qtbot.waitUntil(lambda: bool(started) and window.busy, timeout=10_000)
    assert window.skip_button.isEnabled()
    window.skip_button.click()
    qtbot.waitUntil(lambda: ready(window), timeout=10_000)

    assert window.status("slow") == Status.SKIPPED
    assert window.records["slow"].outcome.detail == "Skipped by you"
    assert window.status("queued") == Status.PASSED


def test_clear_log_empties_the_pane_and_the_report_lines(qtbot: QtBot) -> None:
    window = open_window(qtbot, start_virtual=True)
    assert window.log_lines

    window.clear_button.click()

    assert window.log_view.toPlainText() == ""
    assert window.log_lines == []


def test_drive_changing_tests_run_together_without_writing(qtbot: QtBot) -> None:
    ran: list[str] = []

    def record(key: str) -> DriveTestRun:
        def run(_context: CheckContext, _cancel: CancellationToken) -> Outcome:
            ran.append(key)
            return Outcome(Status.PASSED, "Ran")

        return run

    def changing(key: str, group: Group) -> DriveTest:
        return DriveTest(
            key,
            group,
            key,
            "Changes the drive",
            record(key),
            safety=Safety.CHANGES_DRIVE,
            confirmation="Changes the drive.",
        )

    tests = (
        DriveTest("safe", Group.READING, "Safe", "Reads", record("safe")),
        changing("speed", Group.SPEED),
        changing("tray", Group.TRAY),
        changing("burn", Group.WRITING),
    )
    window = open_window(qtbot, start_virtual=True, tests=tests)
    batches: list[list[str]] = []
    window.confirm_batch = lambda batch: batches.append([t.key for t in batch]) or True

    def no_single(test: DriveTest) -> bool:
        raise AssertionError(f"{test.key} was confirmed on its own")

    window.confirm = no_single
    window.run_changing_button.click()
    qtbot.waitUntil(lambda: ready(window) and not window.queue, timeout=10_000)

    assert batches == [["speed", "tray"]]
    assert ran == ["speed", "tray"]
    assert window.status("burn") == Status.NOT_RUN


@pytest.mark.parametrize(
    ("current", "maximum", "expected"),
    [(1765, 4234, 1765), (4234, 4234, None), (None, 4234, None)],
)
def test_speed_tests_put_back_the_speed_the_drive_had(
    current: int | None, maximum: int, expected: int | None
) -> None:
    assert speed_to_restore(DriveSpeed(current, maximum)) == expected


def test_a_test_that_passed_in_an_earlier_report_shows_its_regression(
    qtbot: QtBot, tmp_path: Path
) -> None:
    def fails(_context: CheckContext, _cancel: CancellationToken) -> Outcome:
        return Outcome(Status.FAILED, "Broken now")

    def passes(_context: CheckContext, _cancel: CancellationToken) -> Outcome:
        return Outcome(Status.PASSED, "Fine")

    tests = (
        DriveTest("edge", Group.EDGES, "Edge", "Reads an edge", fails),
        DriveTest("read", Group.READING, "Read", "Reads", passes),
    )
    window = open_window(qtbot, start_virtual=True, tests=tests)
    earlier = json.loads(json.dumps(window.report()))
    for test in earlier["tests"]:
        test["status"] = Status.PASSED.value
    path = tmp_path / "earlier.json"
    path.write_text(json.dumps(earlier))

    window.compare_with(path)
    run_and_wait(qtbot, window, "edge", "read")

    assert window.items["edge"].text(STATUS) == "Failed · was Passed"
    assert window.items["read"].text(STATUS) == "Passed"
    assert any("Regressed since the report: Edge" in line for line in window.log_lines)


def test_a_report_from_another_disc_is_named_as_such(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = open_window(qtbot, start_virtual=True)
    earlier = json.loads(json.dumps(window.report()))
    earlier["drive"]["toc"] = {"tracks": []}
    path = tmp_path / "earlier.json"
    path.write_text(json.dumps(earlier))

    window.compare_with(path)

    assert any("another disc" in line for line in window.log_lines)
