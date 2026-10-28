"""AccurateRip submission options; submitting results remains unavailable."""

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

        self.action_log = QPlainTextEdit(
            "UI preview. No submission is available until the audio core is connected."
        )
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
        self.submit_button.setToolTip(
            "Submission requires the future audio and network backend."
        )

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
            self.proxy_enabled,
            self.proxy_host,
            self.proxy_port,
            self.proxy_user,
            self.proxy_password,
        ):
            mark_unimplemented(
                control, "Not implemented: AccurateRip submission and networking."
            )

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

        advanced_layout.addWidget(self._create_proxy_group())
        identity = QLineEdit("Not created")
        identity.setReadOnly(True)

        identity_row = QFormLayout()
        identity_row.addRow("Computer identification", identity)
        advanced_layout.addLayout(identity_row)
        return panel

    def _create_proxy_group(self) -> QGroupBox:
        connection_group = QGroupBox("Internet Connection")
        connection = QHBoxLayout(connection_group)

        self.proxy_enabled = QCheckBox("Proxy")
        self.proxy_host = QLineEdit()
        self.proxy_host.setAccessibleName("Proxy server")

        self.proxy_port = QSpinBox()
        self.proxy_port.setRange(1, 65535)
        self.proxy_port.setValue(8080)

        self.proxy_user = QLineEdit()
        self.proxy_password = QLineEdit()
        self.proxy_password.setEchoMode(QLineEdit.EchoMode.Password)

        self.proxy_host.setFixedWidth(120)
        self.proxy_port.setFixedWidth(70)
        self.proxy_user.setFixedWidth(90)
        self.proxy_password.setFixedWidth(90)

        connection.addWidget(self.proxy_enabled)
        connection.addWidget(self.proxy_host, 1)
        connection.addWidget(QLabel("Port"))
        connection.addWidget(self.proxy_port)
        connection.addWidget(QLabel("User Name"))
        connection.addWidget(self.proxy_user)
        connection.addWidget(QLabel("Password"))
        connection.addWidget(self.proxy_password)

        for widget in (
            self.proxy_host,
            self.proxy_port,
            self.proxy_user,
            self.proxy_password,
        ):
            widget.setEnabled(False)
            self.proxy_enabled.toggled.connect(widget.setEnabled)

        return connection_group

    def _toggle_advanced(self, expanded: bool) -> None:
        self.advanced_panel.setVisible(expanded)
        self.advanced_button.setText("Advanced <<" if expanded else "Advanced >>")
        self.adjustSize()
