from dataclasses import replace
from pathlib import Path

import pytest
from support.loudness import request
from support.tagging import read_prefix_tags

from openaudiocopy.application.loudness.scanning import scan_files
from openaudiocopy.application.loudness.tagging import (
    prepare_gain_tags,
    prepare_removal,
)
from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.encoding.queue import EncodingQueue


@pytest.mark.parametrize("mp3", [False, True])
def test_scan_tag_remove_preserves_compressed_audio(tmp_path: Path, mp3: bool) -> None:
    preset = OutputPreset()
    if mp3:
        preset = replace(preset, settings=Mp3Settings())
    item = request(tmp_path, "one", preset)
    queue = EncodingQueue()
    try:
        ids = queue.submit((item,), CancellationToken())
        assert not queue.wait(ids, CancellationToken())[0].error
    finally:
        queue.close()
    path = item.destination
    original = read_prefix_tags(path)
    compressed = path.read_bytes()[original.audio_start :]
    result = scan_files((path,), CancellationToken(), album=True)
    plan = prepare_gain_tags(result, CancellationToken())
    assert apply_changes(plan, CancellationToken()).status == "Completed"
    after = read_prefix_tags(path)
    assert path.read_bytes()[after.audio_start :] == compressed
    assert dict(after.tags.values)["REPLAYGAIN_ALBUM_GAIN"]
    removed = prepare_removal((path,), CancellationToken())
    assert apply_changes(removed, CancellationToken()).status == "Completed"
    after = read_prefix_tags(path)
    assert after.tags == original.tags
    assert path.read_bytes()[after.audio_start :] == compressed


def test_cancelled_album_scan_reuses_only_complete_unchanged_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.application.loudness import scanning

    first = request(tmp_path, "one", OutputPreset())
    second = request(tmp_path, "two", OutputPreset())
    queue = EncodingQueue()
    try:
        ids = queue.submit((first, second), CancellationToken())
        assert all(not t.error for t in queue.wait(ids, CancellationToken()))
    finally:
        queue.close()
    cache = tmp_path / "cache.sqlite3"
    original = scanning.scan_file
    token = CancellationToken()

    def interrupted(
        path: Path, cancel: CancellationToken, progress: scanning.Progress
    ) -> scanning.ScannedFile:
        if path == second.destination:
            token.cancel()
        return original(path, cancel, progress)

    monkeypatch.setattr(scanning, "scan_file", interrupted)
    with pytest.raises(JobCancelled):
        scan_files(
            (first.destination, second.destination), token, album=True, cache_path=cache
        )
    seen = []

    def resumed(
        path: Path, cancel: CancellationToken, progress: scanning.Progress
    ) -> scanning.ScannedFile:
        seen.append(path)
        return original(path, cancel, progress)

    monkeypatch.setattr(scanning, "scan_file", resumed)
    result = scan_files(
        (first.destination, second.destination),
        CancellationToken(),
        album=True,
        cache_path=cache,
    )
    assert seen == [second.destination]
    assert result.album is not None
