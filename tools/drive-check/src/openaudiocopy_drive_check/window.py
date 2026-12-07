"""The bench's window: a drive picker, the test matrix, a log and the report.

Every drive operation runs on a worker thread through the application's
TaskRunner, one at a time, and stops at its next cancellation check when the
user cancels.
"""

import tempfile
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QCloseEvent, QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy import release
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.demo.catalog import VIRTUAL_DISCS, Album, Scenario, album_by_key
from openaudiocopy.demo.workspace import DemoWorkspace, open_workspace
from openaudiocopy.devices.hardware.service import HardwareService
from openaudiocopy.ui.task_runner import TaskResult, TaskRunner

from .checks import ALL_TESTS
from .checks.common import short_identifier, toc_facts, toc_line
from .comparison import Baseline, Change, load_baseline
from .context import CheckContext, DriveChoice
from .environment import system_facts
from .execution import run_test
from .log_view import TestLog, status_color
from .model import DriveTest, DriveTestResult, Group, Outcome, Status
from .report import build_report, write_report

VIRTUAL = "virtual"

# Matrix columns.
TEST, SAFETY, STATUS, DETAIL, DURATION, RUN = range(6)
HEADERS = ("Test", "Type", "Status", "Result", "Time", "")
# A result longer than this shows in full in its tooltip and the log.
RESULT_CHARACTERS = 90


def ask_batch(parent: QWidget, tests: list[DriveTest]) -> bool:
    names = "\n".join(f"• {test.name}" for test in tests)
    answer = QMessageBox.warning(
        parent,
        "Run tests that change the drive",
        f"These tests change the drive's state:\n\n{names}\n\nRun them all?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


def short_result(detail: str) -> str:
    """The first line of a result, cut to fit one table row."""
    first = detail.strip().splitlines()[0] if detail.strip() else ""
    if len(first) <= RESULT_CHARACTERS:
        return first
    return first[: RESULT_CHARACTERS - 1].rstrip() + "…"


def ask(parent: QWidget, test: DriveTest) -> bool:
    answer = QMessageBox.warning(
        parent,
        test.name,
        test.confirmation,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


class DriveCheckWindow(QMainWindow):
    log_message = Signal(str)

    def __init__(
        self,
        *,
        hardware: HardwareService | None = None,
        tests: tuple[DriveTest, ...] = ALL_TESTS,
        virtual_album: str = "quick",
        virtual_scenario: Scenario = Scenario.CLEAN,
        start_virtual: bool = False,
    ) -> None:
        super().__init__()

        self.hardware = hardware or HardwareService()
        self.tests = tests
        self.records = {test.key: DriveTestResult(test) for test in tests}
        self.context: CheckContext | None = None
        self.queue: list[DriveTest] = []
        self.current: DriveTest | None = None
        self.confirm: Callable[[DriveTest], bool] = lambda test: ask(self, test)
        self.confirm_batch: Callable[[list[DriveTest]], bool] = lambda tests: ask_batch(
            self, tests
        )
        # Tests confirmed together for the run in progress.
        self._confirmed: set[str] = set()
        # An earlier exported report this run is compared with.
        self.baseline: Baseline | None = None
        self._start_virtual = start_virtual
        # The virtual drive is for a dry run of the bench itself, offered only
        # when the window was started for one.
        self.dry_run = start_virtual
        self._closing = False
        self._scratch = tempfile.TemporaryDirectory(
            prefix="oac-drive-check-", ignore_cleanup_errors=True
        )
        self._virtual_count = 0
        self._on_finished: Callable[[TaskResult], None] = lambda _result: None
        self.runner = TaskRunner(self)
        self.setWindowTitle(release.title("OpenAudioCopy Drive Check"))
        self.resize(1200, 820)

        # Drive picker and the virtual drive's disc and condition.
        self.drives = QComboBox()
        self.drives.setObjectName("drives")
        self.drives.setMinimumWidth(320)
        self.refresh_button = QPushButton("Refresh drives")
        self.albums = QComboBox()
        self.albums.setObjectName("virtual_albums")
        for album in VIRTUAL_DISCS:
            self.albums.addItem(album.label, album.key)
        self.albums.setCurrentIndex(max(0, self.albums.findData(virtual_album)))
        self.scenarios = QComboBox()
        self.scenarios.setObjectName("virtual_scenarios")
        for scenario in Scenario:
            self.scenarios.addItem(scenario.value, scenario.name)
        self.scenarios.setCurrentIndex(self.scenarios.findData(virtual_scenario.name))
        self.online = QCheckBox("Allow online lookups (AccurateRip, CTDB)")
        self.online.setObjectName("online")
        self.drive_info = QLabel("Looking for drives…")
        self.drive_info.setObjectName("drive_info")
        self.drive_info.setWordWrap(True)
        self.drive_info.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        # The matrix: one group per drive area, one row per test.
        self.matrix = QTreeWidget()
        self.matrix.setObjectName("matrix")
        self.matrix.setColumnCount(len(HEADERS))
        self.matrix.setHeaderLabels(HEADERS)
        self.matrix.setAlternatingRowColors(True)
        header = self.matrix.header()
        header.setSectionResizeMode(TEST, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(DETAIL, QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(False)
        self.items: dict[str, QTreeWidgetItem] = {}
        self.run_buttons: dict[str, QPushButton] = {}
        self._build_matrix()

        # Run controls, the log and the report.
        self.run_safe_button = QPushButton("Run all safe tests")
        self.run_safe_button.setObjectName("run_safe")
        self.run_changing_button = QPushButton("Run tests that change the drive")
        self.run_changing_button.setObjectName("run_changing")
        self.run_changing_button.setToolTip("Every such test except writing to a disc")
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("cancel")
        self.skip_button = QPushButton("Skip test")
        self.skip_button.setObjectName("skip")
        self.skip_button.setToolTip("Stop the running test and go on with the next")
        self.clear_button = QPushButton("Clear log")
        self.clear_button.setObjectName("clear_log")
        # Set while the running test is being stopped to go on with the queue.
        self._skipping = False
        self.export_button = QPushButton("Export report…")
        self.export_button.setObjectName("export")
        self.compare_button = QPushButton("Compare with report…")
        self.compare_button.setObjectName("compare")
        self.compare_button.setToolTip(
            "Mark tests that passed in an earlier report and fail now"
        )
        self.log_view = TestLog()

        picker = QHBoxLayout()
        picker.addWidget(QLabel("Drive:"))
        picker.addWidget(self.drives, 1)
        picker.addWidget(self.refresh_button)
        picker.addWidget(self.online)
        self.virtual_row = QWidget()
        self.virtual_row.setVisible(self.dry_run)
        virtual = QHBoxLayout(self.virtual_row)
        virtual.setContentsMargins(0, 0, 0, 0)
        virtual.addWidget(QLabel("Virtual disc:"))
        virtual.addWidget(self.albums, 1)
        virtual.addWidget(QLabel("Condition:"))
        virtual.addWidget(self.scenarios, 1)
        controls = QHBoxLayout()
        controls.addWidget(self.run_safe_button)
        controls.addWidget(self.run_changing_button)
        controls.addWidget(self.skip_button)
        controls.addWidget(self.cancel_button)
        controls.addWidget(self.clear_button)
        controls.addStretch(1)
        controls.addWidget(self.compare_button)
        controls.addWidget(self.export_button)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.matrix)
        splitter.addWidget(self.log_view)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addLayout(picker)
        layout.addWidget(self.virtual_row)
        layout.addWidget(self.drive_info)
        layout.addWidget(splitter, 1)
        layout.addLayout(controls)
        self.setCentralWidget(central)

        self.runner.completed.connect(self._finished)
        self.log_message.connect(self._append_log)
        self.refresh_button.clicked.connect(self.refresh_drives)
        self.drives.activated.connect(lambda _index: self.select_drive())
        self.albums.activated.connect(lambda _index: self._virtual_changed())
        self.scenarios.activated.connect(lambda _index: self._virtual_changed())
        self.online.toggled.connect(self._online_changed)
        self.run_safe_button.clicked.connect(self.run_safe_tests)
        self.run_changing_button.clicked.connect(self.run_changing_tests)
        self.cancel_button.clicked.connect(self.cancel)
        self.skip_button.clicked.connect(self.skip)
        self.clear_button.clicked.connect(self.log_view.clear_log)
        self.export_button.clicked.connect(self._choose_report)
        self.compare_button.clicked.connect(self._choose_baseline)

        self._update_controls()
        QTimer.singleShot(0, self.refresh_drives)

    # Matrix

    def _build_matrix(self) -> None:
        groups: dict[Group, QTreeWidgetItem] = {}
        for test in self.tests:
            if test.group not in groups:
                group = QTreeWidgetItem((test.group.value,))
                font = group.font(TEST)
                font.setBold(True)
                group.setFont(TEST, font)
                group.setFirstColumnSpanned(True)
                self.matrix.addTopLevelItem(group)
                groups[test.group] = group

            item = QTreeWidgetItem((test.name, test.safety.value))
            item.setToolTip(TEST, test.description)
            if not test.safe:
                item.setToolTip(SAFETY, test.confirmation)
                item.setForeground(SAFETY, QBrush(QColor("#c62828")))
            groups[test.group].addChild(item)
            button = QPushButton("Run")
            button.setObjectName(f"run_{test.key}")
            # A focused button that becomes disabled hands focus to a widget
            # further down, and the list would scroll to it.
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda _checked=False, t=test: self.run_tests([t]))
            self.matrix.setItemWidget(item, RUN, button)
            self.items[test.key] = item
            self.run_buttons[test.key] = button
            self._show_record(self.records[test.key])
        self.matrix.expandAll()

    def _show_record(self, record: DriveTestResult) -> None:
        item = self.items[record.test.key]
        status = record.outcome.status
        item.setText(STATUS, status.value)
        item.setText(DETAIL, short_result(record.outcome.detail))
        item.setToolTip(DETAIL, record.outcome.detail)
        duration = f"{record.seconds:.1f} s" if record.seconds is not None else ""
        item.setText(DURATION, duration)
        color = status_color(status, self.matrix.palette())
        item.setForeground(STATUS, QBrush(color) if color is not None else QBrush())

        font = item.font(STATUS)
        change = self._change(record)
        font.setBold(change == Change.REGRESSED)
        item.setFont(STATUS, font)
        if change is not None and self.baseline is not None:
            previous = self.baseline.statuses[record.test.key].value
            item.setText(STATUS, f"{status.value} · was {previous}")

    def _change(self, record: DriveTestResult) -> Change | None:
        if self.baseline is None:
            return None
        return self.baseline.change(record.test.key, record.outcome.status)

    def _choose_baseline(self) -> None:
        chosen, _filter = QFileDialog.getOpenFileName(
            self, "Compare with report", str(Path.home()), "Drive Check report (*.json)"
        )
        if chosen:
            self.compare_with(Path(chosen))

    def compare_with(self, path: Path) -> None:
        """Compare this run with an exported report from now on."""
        try:
            self.baseline = load_baseline(path)
        except ValueError as error:
            QMessageBox.warning(self, "Compare with report", str(error))
            return
        self.log(f"Comparing with the report of {self.baseline.created_at}")
        facts = self.drive_facts()
        mismatch = self.baseline.mismatch(facts.get("identity"), facts.get("toc"))
        if mismatch:
            self.log(mismatch)
        for record in self.records.values():
            self._show_record(record)
        self._log_changes()

    def _log_changes(self, *, quiet: bool = False) -> None:
        if self.baseline is None:
            return
        changes = [
            (record, self._change(record))
            for record in self.records.values()
            if self._change(record) is not None
        ]
        regressed = [r.test.name for r, c in changes if c == Change.REGRESSED]
        fixed = [r.test.name for r, c in changes if c == Change.FIXED]
        if regressed:
            self.log(f"Regressed since the report: {', '.join(regressed)}")
        if fixed:
            self.log(f"Fixed since the report: {', '.join(fixed)}")
        if not regressed and not fixed and not quiet:
            self.log("No test changed between passing and failing since the report")

    def status(self, key: str) -> Status:
        return self.records[key].outcome.status

    # Drives

    def refresh_drives(self) -> None:
        if self.busy:
            return
        self.log("Looking for drives")
        self._start(self.hardware.discover, self._drives_found)

    def _drives_found(self, result: TaskResult) -> None:
        choices: list[DriveChoice] = []
        if result.error:
            self.log(f"Drive discovery failed: {result.error}")
        elif isinstance(result.value, tuple):
            choices = [
                DriveChoice(
                    identifier=listing.info.identifier,
                    name=listing.info.name,
                    media_present=listing.media_present,
                    unavailable_reason=listing.unavailable_reason,
                )
                for listing in result.value
            ]

        previous = self.drives.currentData()
        self.drives.clear()
        for choice in choices:
            label = f"{choice.name} ({short_identifier(choice.identifier)})"
            if choice.unavailable_reason:
                label += f" — {choice.unavailable_reason}"
            self.drives.addItem(label, choice.identifier)
        if self.dry_run:
            self.drives.addItem("Virtual drive (dry run, no hardware)", VIRTUAL)
        self.log(f"{len(choices)} drive(s) found")
        if not choices and not self.dry_run:
            self.context = None
            self._reset_records()
            self.drive_info.setText(
                "No drive found. Connect one and choose Refresh drives."
            )
            return

        index = self.drives.findData(previous) if previous is not None else -1
        if self._start_virtual or (index < 0 and not choices):
            index = self.drives.findData(VIRTUAL)
        self._start_virtual = False
        self.drives.setCurrentIndex(max(0, index))
        self.select_drive()

    def select_drive(self) -> None:
        """Start a new context for the chosen drive and load its disc."""
        if self.busy:
            return
        identifier = self.drives.currentData()
        if identifier is None:
            return

        self._reset_records()
        self.context = None
        if identifier == VIRTUAL:
            # Widgets are read here; the worker thread must not touch them.
            album = album_by_key(self.albums.currentData())
            scenario = Scenario[self.scenarios.currentData()]
            self._virtual_count += 1
            root = Path(self._scratch.name) / f"virtual-{self._virtual_count}"
            self._start(
                lambda cancel: self._open_virtual(root, album, scenario, cancel),
                self._context_ready,
            )
            return

        context = self._new_context(self.hardware, identifier)
        self._start(lambda cancel: self._prepare(context, cancel), self._context_ready)

    def _virtual_changed(self) -> None:
        if self.drives.currentData() == VIRTUAL:
            self.select_drive()

    def _online_changed(self, online: bool) -> None:
        if self.context is not None:
            self.context.online = online

    def _new_context(
        self,
        hardware: HardwareService,
        identifier: str,
        *,
        workspace: DemoWorkspace | None = None,
    ) -> CheckContext:
        return CheckContext(
            hardware,
            identifier,
            Path(self._scratch.name),
            workspace=workspace,
            online=self.online.isChecked(),
            log=self.log_message.emit,
        )

    def _open_virtual(
        self,
        root: Path,
        album: Album,
        scenario: Scenario,
        cancel: CancellationToken,
    ) -> CheckContext:
        workspace = open_workspace(root, album, scenario)
        cancel.check()
        context = self._new_context(
            workspace.hardware,
            workspace.backend.info.identifier,
            workspace=workspace,
        )
        return self._prepare(context, cancel)

    @staticmethod
    def _prepare(context: CheckContext, cancel: CancellationToken) -> CheckContext:
        if context.identity is None:
            try:
                context.identity = context.hardware.identity(context.identifier, cancel)
            except DeviceError as error:
                context.log(f"The drive did not report its identity: {error}")
        try:
            context.load_disc(cancel)
        except DeviceError as error:
            context.disc_problem = str(error)
        return context

    def _context_ready(self, result: TaskResult) -> None:
        if isinstance(result.value, CheckContext):
            self.context = result.value
            self.log(f"Selected {self.drives.currentText()}")
        elif result.error:
            self.log(f"The drive could not be opened: {result.error}")
        self._show_drive()

    def _show_drive(self) -> None:
        context = self.context
        if context is None:
            self.drive_info.setText("No drive selected.")
            return

        lines = [self.drives.currentText()]
        if context.workspace is not None:
            lines[0] = f"{context.workspace.backend.info.name} (virtual, dry run)"
        identity = context.identity
        if identity is not None:
            lines.append(f"{identity.model} {identity.firmware}")
            self.drive_info.setToolTip(
                f"Read path {identity.transport}, connected by {identity.connection}"
            )
        else:
            lines.append("Identity unknown")
        if context.drive is not None:
            lines.append(f"Disc: {toc_line(context.drive.layout)}")
        else:
            lines.append(f"Disc: {context.disc_problem or 'not loaded'}")
        self.drive_info.setText(" · ".join(lines))

    def _reset_records(self) -> None:
        for test in self.tests:
            self.records[test.key] = DriveTestResult(test)
            self._show_record(self.records[test.key])

    # Running tests

    @property
    def busy(self) -> bool:
        return self.runner.busy

    def run_changing_tests(self) -> None:
        """Every test that changes the drive, except those that write a disc,
        confirmed once for all of them."""
        tests = [
            test for test in self.tests if not test.safe and test.group != Group.WRITING
        ]
        if self.busy or self.context is None or not tests:
            return
        if not self.confirm_batch(tests):
            return
        self._confirmed = {test.key for test in tests}
        self.run_tests(tests)

    def run_safe_tests(self) -> None:
        self.run_tests([test for test in self.tests if test.safe])

    def run_tests(self, tests: list[DriveTest]) -> None:
        if self.busy or self.context is None:
            return
        self.queue = self._with_prerequisites(tests, self.context)
        self._next()

    def _with_prerequisites(
        self, tests: list[DriveTest], context: CheckContext
    ) -> list[DriveTest]:
        """Put a test another one needs before it, unless it already ran."""
        by_key = {test.key: test for test in self.tests}
        queue: list[DriveTest] = []
        for test in tests:
            needed = by_key.get(test.needs)
            if (
                needed is not None
                and needed not in queue
                and not test.ready(context)
                and self.status(needed.key) != Status.PASSED
            ):
                queue.append(needed)
            if test not in queue:
                queue.append(test)
        return queue

    def _next(self) -> None:
        while self.queue and self.context is not None and not self._closing:
            context = self.context
            test = self.queue.pop(0)
            confirmed = test.safe or test.key in self._confirmed
            if not confirmed and not self.confirm(test):
                record = DriveTestResult(test, Outcome(Status.SKIPPED, "Not confirmed"))
                self.records[test.key] = record
                self._show_record(record)
                self.log_view.begin(test)
                self.log_view.step("Nothing was sent")
                self.log_view.result(record)
                continue

            self.current = test
            self.records[test.key] = DriveTestResult(test, Outcome(Status.RUNNING, ""))
            self._show_record(self.records[test.key])
            self.log_view.begin(test)
            self._start(
                lambda cancel, t=test, c=context: run_test(t, c, cancel),
                self._test_finished,
            )
            return
        if self.current is not None:
            self._log_changes(quiet=True)
        self.current = None
        self._confirmed = set()
        self._update_controls()

    def _test_finished(self, result: TaskResult) -> None:
        test = self.current
        assert test is not None
        record = result.value
        skipped, self._skipping = self._skipping, False
        if skipped and (
            result.cancelled
            or (
                isinstance(record, DriveTestResult)
                and record.outcome.status == Status.CANCELLED
            )
        ):
            record = DriveTestResult(test, Outcome(Status.SKIPPED, "Skipped by you"))
        if not isinstance(record, DriveTestResult):
            # run_test reports a test's failure itself; this is the bench's.
            outcome = Outcome(Status.FAILED, result.error or "No result")
            if result.cancelled:
                outcome = Outcome(Status.CANCELLED, "Cancelled")
            record = DriveTestResult(test, outcome)
        self.records[test.key] = record
        self._show_record(record)
        self.log_view.result(record)
        self._show_drive()
        self._next()

    def skip(self) -> None:
        """Stop the running test only; the queued tests still run."""
        if self.current is None or not self.busy:
            return
        self._skipping = True
        self.runner.cancel()

    def cancel(self) -> None:
        if self.queue:
            self.log(f"Cancelled; {len(self.queue)} queued test(s) not run")
        self.queue.clear()
        self.runner.cancel()

    def _start(
        self,
        operation: Callable[[CancellationToken], object],
        finished: Callable[[TaskResult], None],
    ) -> None:
        self._on_finished = finished
        self.runner.start(operation)
        self._update_controls()

    def _finished(self, result: TaskResult) -> None:
        if self._closing:
            self.queue.clear()
            self.close()
            return
        self._on_finished(result)
        self._update_controls()

    def _update_controls(self) -> None:
        busy = self.busy
        ready = not busy and self.context is not None
        for button in self.run_buttons.values():
            button.setEnabled(ready)
        self.run_safe_button.setEnabled(ready)
        self.run_changing_button.setEnabled(ready)
        self.cancel_button.setEnabled(busy)
        self.skip_button.setEnabled(busy and self.current is not None)
        self.export_button.setEnabled(not busy)
        for widget in (self.drives, self.refresh_button, self.albums, self.scenarios):
            widget.setEnabled(not busy)

    # Log and report

    def log(self, message: str) -> None:
        self.log_view.note(message)

    def _append_log(self, message: str) -> None:
        """A line from the worker: a step of the running test, or a note."""
        if self.current is not None:
            self.log_view.step(message)
        else:
            self.log_view.note(message)

    @property
    def log_lines(self) -> list[str]:
        return self.log_view.lines

    def drive_facts(self) -> dict[str, object]:
        context = self.context
        if context is None:
            return {"name": "none selected"}

        facts: dict[str, object] = {
            "name": self.drives.currentText(),
            "identifier": context.identifier,
            "virtual": context.virtual,
            "backend": type(context.hardware.backend).__name__,
            "identity": asdict(context.identity) if context.identity else None,
        }
        if context.workspace is not None:
            facts["virtual_disc"] = context.workspace.album.key
            facts["virtual_condition"] = context.workspace.scenario.name.lower()
        if context.drive is not None:
            facts["disc"] = toc_line(context.drive.layout)
            facts["toc"] = toc_facts(context.drive.layout)
        else:
            facts["disc"] = context.disc_problem or "not loaded"
        return facts

    def report(self) -> dict[str, object]:
        return build_report(
            [self.records[test.key] for test in self.tests],
            system=system_facts(),
            drive=self.drive_facts(),
            log=self.log_lines,
            online=self.online.isChecked(),
        )

    def export_report(self, base: Path) -> tuple[Path, Path]:
        paths = write_report(base, self.report())
        self.log(f"Report written: {paths[0].name}, {paths[1].name}")
        return paths

    def _choose_report(self) -> None:
        identity = self.context.identity if self.context else None
        model = identity.model if identity else "drive"
        name = "-".join(
            (
                "drive-check",
                "".join(c if c.isalnum() else "-" for c in model).strip("-").lower(),
                datetime.now().strftime("%Y%m%d-%H%M"),
            )
        )
        chosen, _filter = QFileDialog.getSaveFileName(
            self,
            "Export report",
            str(Path.home() / f"{name}.md"),
            "Markdown and JSON report (*.md)",
        )
        if not chosen:
            return
        try:
            markdown_path, json_path = self.export_report(Path(chosen))
        except OSError as error:
            QMessageBox.critical(self, "Export report", str(error))
            return
        QMessageBox.information(
            self,
            "Export report",
            f"Wrote {markdown_path.name} and {json_path.name}.",
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.busy:
            # Wait for the worker to stop before Qt deletes anything.
            self._closing = True
            self.cancel()
            event.ignore()
            return
        super().closeEvent(event)
        self._scratch.cleanup()
