import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from openaudiocopy.application.tagging import job
from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.audiofiles.tagging.model import PrefixTags
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit
from openaudiocopy.outputs import replacement


def test_rename_updates_only_selected_cue_references(tagged_file: Path) -> None:
    original = tagged_file.read_bytes()
    cue = tagged_file.with_suffix(".cue")
    other = tagged_file.parent / "other.cue"
    text = (
        f'REM PRIVATE "keep me"\r\nFILE "{tagged_file.name}" WAVE\r\n'
        "  TRACK 01 AUDIO\r\n    INDEX 01 00:00:00\r\n"
    )
    cue.write_bytes(text.encode("utf-16"))
    other.write_bytes(text.encode())
    token = CancellationToken()
    files = scan_files((tagged_file,), token)
    plan = prepare_changes(
        files,
        {},
        token,
        naming=NamingSettings(track="%tracknr2% - %title%", folder="%albumtitle%"),
        cue_paths=(cue,),
    )
    result = apply_changes(plan, token)
    assert result.status == "Completed", result.error
    target = plan.files[0].destination
    assert target.read_bytes() == original
    assert not tagged_file.exists()
    assert cue.read_bytes().decode("utf-16") == text.replace(
        tagged_file.name, "Album/" + target.name
    )
    # A CUE sheet that does not name the file is left byte for byte.
    assert other.read_bytes() == text.encode()


def test_failed_source_removal_rolls_back_tags_names_and_cue(
    tagged_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = CancellationToken()
    cue = tagged_file.with_suffix(".cue")
    cue.write_text(f'FILE "{tagged_file.name}" WAVE\n')
    original = tagged_file.read_bytes(), cue.read_bytes()
    edit = TagEdit((FieldEdit("TITLE", ("New",)),))
    plan = prepare_changes(
        scan_files((tagged_file,), token),
        {tagged_file: edit},
        token,
        naming=NamingSettings(track="%title%"),
        cue_paths=(cue,),
    )
    rename = os.rename

    def fail(source: Path, destination: Path) -> None:
        # Removing the old name moves the file aside until the group is durable.
        if Path(source) == tagged_file:
            raise PermissionError("Source is busy")
        rename(source, destination)

    monkeypatch.setattr(replacement.os, "rename", fail)
    result = apply_changes(plan, token)
    assert result.status == "Failed", result.error
    assert tagged_file.read_bytes() == original[0]
    assert cue.read_bytes() == original[1]
    assert not plan.files[0].destination.exists()
    assert all(f.status == "Unchanged" for f in result.files)


def test_changed_file_or_existing_destination_is_not_overwritten(
    tagged_file: Path,
) -> None:
    token = CancellationToken()
    files = scan_files((tagged_file,), token)
    plan = prepare_changes(files, {}, token, naming=NamingSettings(track="New"))
    target = plan.files[0].destination
    target.write_bytes(b"Unrelated file")
    original = tagged_file.read_bytes()
    assert apply_changes(plan, token).status == "Failed"
    assert target.read_bytes() == b"Unrelated file"
    assert tagged_file.read_bytes() == original
    target.unlink()
    tagged_file.write_bytes(original + b"Changed")
    assert apply_changes(plan, token).status == "Failed"
    assert tagged_file.read_bytes() == original + b"Changed"
    assert not target.exists()


def test_cancel_during_publication_restores_originals(
    tagged_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = CancellationToken()
    cue = tagged_file.with_suffix(".cue")
    cue.write_text(f'FILE "{tagged_file.name}" WAVE\n')
    original = tagged_file.read_bytes(), cue.read_bytes()
    plan = prepare_changes(
        scan_files((tagged_file,), token),
        {},
        token,
        naming=NamingSettings(track="New"),
        cue_paths=(cue,),
    )
    place = replacement.place

    def cancel_after_publish(source: Path, target: Path) -> None:
        place(source, target)
        if target == plan.files[0].destination:
            token.cancel()

    monkeypatch.setattr(replacement, "place", cancel_after_publish)
    result = apply_changes(plan, token)
    assert result.status == "Cancelled"
    assert tagged_file.read_bytes() == original[0]
    assert cue.read_bytes() == original[1]
    assert not plan.files[0].destination.exists()


def test_cleanup_failure_is_separate_from_completed_updates(
    tagged_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = CancellationToken()
    plan = prepare_changes(
        scan_files((tagged_file,), token), {}, token, naming=NamingSettings(track="New")
    )
    folders = []

    def fail(path: Path) -> None:
        folders.append(path)
        raise PermissionError("Folder is busy")

    monkeypatch.setattr(job, "shutil", SimpleNamespace(rmtree=fail))
    result = apply_changes(plan, token)
    assert result.status == "Completed"
    assert result.cleanup_warning
    assert plan.files[0].destination.is_file()
    assert not tagged_file.exists()
    for folder in folders:
        shutil.rmtree(folder)


def test_duplicate_output_names_are_refused_before_write(tagged_file: Path) -> None:
    token = CancellationToken()
    other = tagged_file.with_stem("other")
    shutil.copyfile(tagged_file, other)
    files = scan_files((tagged_file, other), token)
    with pytest.raises(ValueError, match="same name"):
        prepare_changes(files, {}, token, naming=NamingSettings(track="Same"))


def test_read_access_time_changes_do_not_invalidate_audio_or_cue(
    tagged_file: Path,
) -> None:
    cue = tagged_file.with_suffix(".cue")
    cue.write_text(f'FILE "{tagged_file.name}" WAVE\n')
    for path in (tagged_file, cue):
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns - 86400 * 10**9, stat.st_mtime_ns))

    token = CancellationToken()
    plan = prepare_changes(
        scan_files((tagged_file,), token),
        {},
        token,
        naming=NamingSettings(track="Changed"),
        cue_paths=(cue,),
    )
    result = apply_changes(plan, token)
    assert result.status == "Completed", result.error


def test_selected_files_can_exchange_names_without_losing_audio(
    tagged_file: Path,
) -> None:
    token = CancellationToken()
    other = tagged_file.with_stem("other")
    shutil.copyfile(tagged_file, other)
    edit_other = TagEdit((FieldEdit("TITLE", ("Distinct",)),))
    assert (
        apply_changes(
            prepare_changes(scan_files((other,), token), {other: edit_other}, token),
            token,
        ).status
        == "Completed"
    )
    before = tagged_file.read_bytes(), other.read_bytes()
    edits = {
        tagged_file: TagEdit((FieldEdit("TITLE", (other.stem,)),)),
        other: TagEdit((FieldEdit("TITLE", (tagged_file.stem,)),)),
    }
    files = scan_files((tagged_file, other), token)
    plan = prepare_changes(files, edits, token, naming=NamingSettings(track="%title%"))
    result = apply_changes(plan, token)
    assert result.status == "Completed", result.error
    from support.tagging import read_prefix_tags

    for file, original in zip(result.files, before, strict=True):
        info = read_prefix_tags(file.destination)
        source = next(f for f in files if f.path == file.source)
        assert isinstance(source.metadata, PrefixTags)
        assert (
            file.destination.read_bytes()[info.audio_start :]
            == original[source.metadata.audio_start :]
        )


def test_renaming_matches_case_variant_cue_by_file_identity(tagged_file: Path) -> None:
    alternate = tagged_file.with_name(tagged_file.name.upper())
    if not alternate.exists() or not alternate.samefile(tagged_file):
        pytest.skip("Requires a case-insensitive filesystem")
    original = tagged_file.read_bytes()
    cue = tagged_file.with_suffix(".cue")
    cue.write_text(f'FILE "{alternate.name}" WAVE\n')
    token = CancellationToken()
    plan = prepare_changes(
        scan_files((tagged_file,), token),
        {},
        token,
        naming=NamingSettings(track="Renamed"),
        cue_paths=(cue,),
    )
    result = apply_changes(plan, token)
    assert result.status == "Completed", result.error
    target = plan.files[0].destination
    assert cue.read_text() == f'FILE "{target.name}" WAVE\n'
    assert target.read_bytes() == original
    assert not alternate.exists()


def test_cue_matching_does_not_conflate_distinct_files(tagged_file: Path) -> None:
    from openaudiocopy.application.tagging.cue import rewrite_cue

    other = tagged_file.with_name("distinct" + tagged_file.suffix)
    shutil.copyfile(tagged_file, other)
    cue = tagged_file.with_suffix(".cue")
    data = f'FILE "{other.name}" WAVE\n'.encode()
    target = tagged_file.with_stem("Renamed")
    assert rewrite_cue(data, cue, {tagged_file: target}) == data


def test_identity_matching_with_a_filesystem_alias(tagged_file: Path) -> None:
    # Works on case-sensitive hosts too. The selected batch addresses the same
    # file through a different filesystem name, without inventing case rules.
    from openaudiocopy.application.tagging.cue import rewrite_cue

    alias = tagged_file.with_stem("alias")
    os.link(tagged_file, alias)
    cue = tagged_file.with_suffix(".cue")
    data = f'FILE "{alias.name}" WAVE\n'.encode()
    target = tagged_file.with_stem("Renamed")
    assert rewrite_cue(data, cue, {tagged_file: target}) == (
        f'FILE "{target.name}" WAVE\n'.encode()
    )
