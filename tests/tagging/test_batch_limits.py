import io
import shutil
from pathlib import Path

import pytest
from PIL import Image
from pytestqt.qtbot import QtBot

from openaudiocopy.application.tagging import prepare
from openaudiocopy.audiofiles.tagging.adapter import prepare_tags
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioPicture
from openaudiocopy.core.tagging.model import TagEdit
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.tagging.window import TagFilesDialog


@pytest.fixture
def added_artwork() -> TagEdit:
    stream = io.BytesIO()
    Image.new("RGB", (128, 128), "navy").save(stream, format="BMP")
    return TagEdit(pictures=(AudioPicture(stream.getvalue()),))


def test_prepared_batch_limit_stops_before_processing_remaining_files(
    tagged_file: Path, added_artwork: TagEdit, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = tuple(tagged_file.with_stem(f"track-{index}") for index in range(4))
    original = tagged_file.read_bytes()
    for path in paths:
        shutil.copyfile(tagged_file, path)
    token = CancellationToken()
    files = prepare.scan_files(paths, token)
    first = files[0]
    prepared = prepare_tags(first.path, first.path, first.metadata, added_artwork)

    # Scale the batch cap down, retaining real FLAC/ID3 serialization and its
    # per-file framing. Each original fits; repeated new artwork crosses the cap.
    limit = 2 * prepared.byte_count
    assert sum(file.metadata.byte_count for file in files) < limit
    monkeypatch.setattr(prepare, "MAX_BATCH_METADATA_BYTES", limit)
    files = prepare.scan_files(paths, token)
    edits = {path: added_artwork for path in paths}

    plan = prepare.prepare_changes(files[:2], edits, token)
    assert sum(file.prepared.byte_count for file in plan.files) == limit
    visited: list[int] = []
    with pytest.raises(ValueError, match="Prepared metadata exceeds"):
        prepare.prepare_changes(
            files,
            edits,
            token,
            progress=lambda _text, index, _total: visited.append(index),
        )
    assert visited == [0, 1, 2]

    monkeypatch.setattr(prepare, "MAX_BATCH_METADATA_BYTES", limit - 1)
    with pytest.raises(ValueError, match="Prepared metadata exceeds"):
        prepare.prepare_changes(files[:2], edits, token)
    assert all(path.read_bytes() == original for path in paths)


def test_review_reports_limit_and_allows_correcting_artwork(
    tagged_file: Path,
    added_artwork: TagEdit,
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    original = tagged_file.read_bytes()
    dialog = TagFilesDialog((tagged_file,), Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: bool(dialog.files) and not dialog.busy)
    source = dialog.files[0]
    enlarged = prepare_tags(source.path, source.path, source.metadata, added_artwork)
    limit = enlarged.byte_count - 1
    assert source.metadata.byte_count < limit
    monkeypatch.setattr(prepare, "MAX_BATCH_METADATA_BYTES", limit)

    dialog.update_edits({source.path: added_artwork})
    dialog.review.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.plan is None
    assert "Prepared metadata exceeds" in dialog.status.text()
    assert not dialog.apply.isEnabled()
    assert dialog.review.isEnabled() and dialog.fields_panel.isEnabled()
    assert tagged_file.read_bytes() == original

    dialog.reset_edits()
    dialog.review.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.plan is not None and dialog.apply.isEnabled()
    assert tagged_file.read_bytes() == original
    dialog.reject()
