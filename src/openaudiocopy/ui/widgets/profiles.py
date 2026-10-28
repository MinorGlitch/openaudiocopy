"""Profile selector and commands at the bottom of the main window."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QWidget


class ProfileBar(QWidget):
    command_requested = Signal(str)

    def __init__(self) -> None:
        super().__init__()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(6)

        self.status = QLabel("No audio CD in drive")
        self.status.setMinimumWidth(190)
        layout.addWidget(self.status)

        self.selector = QComboBox()
        self.selector.setAccessibleName("Configuration profile")
        self.selector.setMinimumWidth(230)
        self.selector.addItem("Default (Complete)")
        layout.addWidget(self.selector)

        for name, label in (
            ("load_profile", "Load"),
            ("save_profile", "Save"),
            ("new_profile", "New"),
            ("delete_profile", "Delete"),
        ):
            button = QPushButton(label)
            button.setFixedWidth(62)
            button.clicked.connect(
                lambda _checked=False, command=name: self.command_requested.emit(
                    command
                )
            )
            layout.addWidget(button)

        layout.addStretch()
        self.notice = QLabel()
        self.notice.setObjectName("demoNotice")
        layout.addWidget(self.notice)
