"""EAC's Submit AccurateRip Results window, saying why nothing can be sent.

AccurateRip accepts results only from EAC and dBpoweramp, which send them
through AccurateRip's licensed library, and its submission format is not
published. The window keeps EAC's layout and explains this; OpenAudioCopy
sends whole-disc rips to CUETools DB instead.
"""

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.ui.availability import mark_unimplemented

UNAVAILABLE = "AccurateRip accepts results only from EAC and dBpoweramp."
EXPLANATION = (
    "AccurateRip accepts results only from EAC and dBpoweramp, which send "
    "them through AccurateRip's licensed library. Its submission format is "
    "not published, so OpenAudioCopy cannot send results to AccurateRip.\n\n"
    "OpenAudioCopy still checks every rip against AccurateRip, and it sends "
    "whole-disc rips to CUETools DB. OAC Options → Audio Plugins has the "
    "settings for that."
)


class AccurateRipSubmissionDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, *, track_count: int = 0) -> None:
        super().__init__(parent)

        self.setWindowTitle("Submit AccurateRip Results")
        self.setMinimumWidth(760)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Tracks Submitting: {track_count}"))

        description = QLabel(
            "Submissions to AccurateRip contain CD drive offsets "
            "and ripping results (no audio). "
            "It is recommended data is submitted no sooner than once a month."
        )
        description.setWordWrap(True)
        layout.addWidget(description)
        layout.addWidget(QLabel("Action"))

        self.action_log = QPlainTextEdit(EXPLANATION)
        self.action_log.setReadOnly(True)
        self.action_log.setMinimumHeight(150)
        layout.addWidget(self.action_log)

        reminder = QHBoxLayout()
        self.reminder = QCheckBox("Schedule submission reminder every")

        self.reminder_days = QSpinBox()
        self.reminder_days.setRange(1, 365)
        self.reminder_days.setValue(30)
        self.reminder_days.setEnabled(False)
        self.reminder.toggled.connect(self.reminder_days.setEnabled)

        reminder.addWidget(self.reminder)
        reminder.addWidget(self.reminder_days)
        reminder.addWidget(QLabel("days"))
        reminder.addStretch()
        layout.addLayout(reminder)

        buttons = QHBoxLayout()
        buttons.addStretch()

        self.submit_button = QPushButton("Submit Now")
        self.submit_button.setEnabled(False)

        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.accept)

        self.advanced_button = QPushButton("Advanced >>")
        self.advanced_button.setCheckable(True)
        self.advanced_button.toggled.connect(self._toggle_advanced)
        buttons.addWidget(self.submit_button)
        buttons.addWidget(self.close_button)
        buttons.addStretch()
        buttons.addWidget(self.advanced_button)
        layout.addLayout(buttons)

        self.advanced_panel = self._create_advanced_panel()
        layout.addWidget(self.advanced_panel)
        self.advanced_panel.hide()

        for control in (
            self.submit_button,
            self.reminder,
            self.reminder_days,
            self.online,
            self.local,
        ):
            mark_unimplemented(control, UNAVAILABLE)

    def _create_advanced_panel(self) -> QWidget:
        panel = QWidget()
        advanced_layout = QVBoxLayout(panel)
        advanced_layout.setContentsMargins(0, 0, 0, 0)

        database_group = QGroupBox("AccurateRip Database")
        database = QVBoxLayout(database_group)

        self.online = QRadioButton("Online (recommended)")
        self.local = QRadioButton("Local")
        self.online.setChecked(True)
        database.addWidget(self.online)
        database.addWidget(self.local)
        database.addWidget(QLabel("Offline Database installed: No"))
        advanced_layout.addWidget(database_group)

        # Web requests use the proxy from Database Options → Proxy.
        identity = QLineEdit("Not created")
        identity.setReadOnly(True)

        identity_row = QFormLayout()
        identity_row.addRow("Computer identification", identity)
        advanced_layout.addLayout(identity_row)
        return panel

    def _toggle_advanced(self, expanded: bool) -> None:
        self.advanced_panel.setVisible(expanded)
        self.advanced_button.setText("Advanced <<" if expanded else "Advanced >>")
        self.adjustSize()
