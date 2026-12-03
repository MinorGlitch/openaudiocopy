"""Answer the layout editor's questions unless a test answers them itself."""

import pytest
from PySide6.QtWidgets import QMessageBox, QWidget


@pytest.fixture(autouse=True)
def questions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Questions asked through QMessageBox.question, each answered Yes.

    Closing a window with unsaved layout edits asks before leaving; tests that
    end with edits would otherwise wait for an answer.
    """
    asked: list[str] = []

    def answer(
        _parent: QWidget | None, _title: str, text: str, *_args: object
    ) -> object:
        asked.append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", answer)
    return asked
