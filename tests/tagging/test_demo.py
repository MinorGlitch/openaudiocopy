"""Tag virtual-disc outputs using the same file service as real extractions."""

from pathlib import Path

import pytest

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from tagging.helpers import read_prefix_tags


def test_virtual_album_tags_names_and_compressed_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.CLEAN
    )
    drive = workspace.drive
    plan = make_plan(
        drive.info,
        drive.layout,
        [t.number for t in drive.layout.tracks],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=True, use_ctdb=True),
        encodings=(
            OutputPreset(),
            OutputPreset(identifier="mp3", settings=Mp3Settings()),
        ),
        encoding_workers=2,
    )
    token = CancellationToken()
    extraction = extract(
        plan,
        drive,
        token,
        lambda _: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    assert extraction.phase == JobPhase.COMPLETED, extraction.failure
    assert extraction.ctdb[0].status == VerificationStatus.VERIFIED
    paths = tuple(o.path for o in extraction.outputs)
    assert {p.suffix for p in paths} == {".flac", ".mp3"}
    files = scan_files(paths, token)
    tails = {
        f.path: f.path.read_bytes()[read_prefix_tags(f.path).audio_start :]
        for f in files
    }
    edit = TagEdit(
        (
            FieldEdit("ALBUM", ("Edited virtual album",)),
            FieldEdit("ARTIST", ("First performer", "Second performer")),
        )
    )
    changes = prepare_changes(
        files,
        dict.fromkeys(paths, edit),
        token,
        naming=NamingSettings(track="%tracknr2% - %title%", folder="%albumtitle%"),
    )
    result = apply_changes(changes, token)
    assert result.status == "Completed", result.error
    for file in result.files:
        metadata = read_prefix_tags(file.destination)
        assert (
            file.destination.read_bytes()[metadata.audio_start :] == tails[file.source]
        )
        assert [v for k, v in metadata.tags.values if k == "ARTIST"] == [
            "First performer",
            "Second performer",
        ]
        assert file.destination.parent.name == "Edited virtual album"
