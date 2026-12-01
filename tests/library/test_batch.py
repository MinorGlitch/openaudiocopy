"""Queries survive interruption and never commit unreviewed or stale metadata."""

import tracemalloc
from dataclasses import replace
from pathlib import Path

import pytest
from support.library import disc

from openaudiocopy.application.library_layout import lookup_layout
from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.application.metadata_batch import run_lookups
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.external.musicbrainz.disc import disc_id
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.lookups import LookupState, LookupStore
from openaudiocopy.library.merge import MergeMode
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.query import LibraryQuery, delete_records, search_library
from openaudiocopy.library.repository import Library, StalePreviewError
from openaudiocopy.metadata.models import LookupResult, MetadataCandidate
from openaudiocopy.metadata.selection import changes, select_changes
from openaudiocopy.persistence.locking import FileLock
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.state import Disc, Track


class Provider:
    def __init__(self, record: DiscRecord) -> None:
        self.record = replace(
            record,
            metadata=replace(record.metadata, title="Proposed", genre="A; B"),
            tags=(("GENRE", "A"), ("GENRE", "B")),
        )
        self.calls = 0
        self.cancel = False

    def lookup(
        self, layout: DiscLayout, cancel: CancellationToken, *, mode: FetchMode
    ) -> LookupResult:
        self.calls += 1
        if self.cancel:
            cancel.cancel()
            cancel.check()
        return LookupResult(
            (
                MetadataCandidate(self.record, "MusicBrainz", "Edition 1"),
                MetadataCandidate(self.record, "MusicBrainz", "Edition 2"),
            ),
            "Saved response",
        )


def prepared(
    tmp_path: Path,
) -> tuple[Library, LookupStore, Provider, dict[str, MetadataService]]:
    library = Library(tmp_path / "library.sqlite")
    record = disc()
    library.commit(library.preview((record,)), {0: MergeMode.SEPARATE})
    rows = search_library(library, LibraryQuery(), CancellationToken()).rows
    store = LookupStore(library)
    store.enqueue(rows, "musicbrainz", CancellationToken())
    provider = Provider(library.get(rows[0].identifier))
    services = {"musicbrainz": MetadataService(library.path, provider)}
    return library, store, provider, services


def test_cancel_restart_review_and_repeated_tags(tmp_path: Path) -> None:
    library, store, provider, services = prepared(tmp_path)
    original = library.get(library.list_discs()[0][0])
    provider.cancel = True
    with pytest.raises(JobCancelled):
        run_lookups(
            store, services, CancellationToken(), lambda _: None, mode=FetchMode.OFFLINE
        )
    assert store.next_pending() is not None
    provider.cancel = False
    resumed = LookupStore(Library(library.path))
    assert (
        run_lookups(
            resumed,
            services,
            CancellationToken(),
            lambda _: None,
            mode=FetchMode.OFFLINE,
        )
        == 1
    )
    jobs, _ = resumed.list()
    assert jobs[0].state == LookupState.READY
    assert library.get(original.identifier) == original
    current, response = resumed.review(jobs[0])
    assert len(response.candidates) == 2
    candidate = response.candidates[0].record
    selected = select_changes(current, candidate, changes(current, candidate))
    result = resumed.apply(jobs[0], selected, CancellationToken())
    assert result.metadata.title == "Proposed"
    assert result.tags == (("GENRE", "A"), ("GENRE", "B"))
    assert result.artwork == original.artwork
    assert result.tracks[0].start == original.tracks[0].start
    assert resumed.list()[0][0].state == LookupState.APPLIED


def test_edits_during_lookup_or_review_are_never_overwritten(tmp_path: Path) -> None:
    library, store, provider, services = prepared(tmp_path)
    run_lookups(
        store, services, CancellationToken(), lambda _: None, mode=FetchMode.OFFLINE
    )
    job = store.list()[0][0]
    current, _ = store.review(job)
    library.update(
        replace(current, metadata=replace(current.metadata, title="My edit")),
        current.content_hash,
    )
    with pytest.raises(StalePreviewError):
        store.review(job)
    with pytest.raises(StalePreviewError):
        store.apply(job, current, CancellationToken())
    assert library.get(current.identifier).metadata.title == "My edit"
    rows = search_library(library, LibraryQuery(), CancellationToken()).rows
    store.enqueue(rows, "musicbrainz", CancellationToken())
    latest = library.get(current.identifier)
    library.update(replace(latest, artwork=()), latest.content_hash)
    run_lookups(
        store, services, CancellationToken(), lambda _: None, mode=FetchMode.OFFLINE
    )
    assert provider.calls == 1
    assert store.list()[0][0].state == LookupState.ERROR


def test_removal_and_requeue_make_old_response_unusable(tmp_path: Path) -> None:
    library, store, _, services = prepared(tmp_path)
    run_lookups(
        store, services, CancellationToken(), lambda _: None, mode=FetchMode.OFFLINE
    )
    job = store.list()[0][0]
    current, _ = store.review(job)
    rows = search_library(library, LibraryQuery(), CancellationToken()).rows
    store.enqueue(rows, "musicbrainz", CancellationToken())
    with pytest.raises(StalePreviewError):
        store.apply(job, current, CancellationToken())
    delete_records(library, rows, CancellationToken())
    assert store.list() == ((), 0)


def test_missing_positions_report_attention_and_run_lock_is_exclusive(
    tmp_path: Path,
) -> None:
    library, store, _, services = prepared(tmp_path)
    lock = FileLock(library.path.with_suffix(".metadata.lock"))
    try:
        with pytest.raises(OSError, match="another instance"):
            run_lookups(
                store,
                services,
                CancellationToken(),
                lambda _: None,
                mode=FetchMode.OFFLINE,
            )
    finally:
        lock.close()
    with pytest.raises(ValueError, match="positions"):
        lookup_layout(replace(disc(), lead_out=None))


def test_review_cannot_change_archived_durations(tmp_path: Path) -> None:
    _, store, _, services = prepared(tmp_path)
    run_lookups(
        store, services, CancellationToken(), lambda _: None, mode=FetchMode.OFFLINE
    )
    job = store.list()[0][0]
    current, _ = store.review(job)
    changed = replace(current, tracks=(replace(current.tracks[0], duration=None),))
    assert changed.toc_hash == current.toc_hash
    with pytest.raises(ValueError, match="positions"):
        store.apply(job, changed, CancellationToken())
    assert store.library.get(current.identifier) == current


def test_queue_page_does_not_load_saved_responses(tmp_path: Path) -> None:
    library, store, _, _ = prepared(tmp_path)
    for index in range(12):
        library.commit(
            library.preview((disc(f"Large result {index}"),)), {0: MergeMode.SEPARATE}
        )
    store.enqueue(
        search_library(library, LibraryQuery(), CancellationToken()).rows,
        "musicbrainz",
        CancellationToken(),
    )
    for job in store.list()[0]:
        response = LookupResult(
            candidates=(MetadataCandidate(library.get(job.disc_id), "Provider", "1"),),
            description="x" * (1024 * 1024),
        )
        store.finish(job, response)
    tracemalloc.start()
    try:
        jobs, count = store.list()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(jobs) == count == 13
    assert peak < 1024 * 1024  # Summaries, not thirteen megabytes of response text.


@pytest.mark.parametrize("data_session", [False, True])
def test_saved_mixed_disc_uses_the_inserted_audio_toc(data_session: bool) -> None:
    data_start = 12900 if data_session else 1500
    data_end = data_start + 700
    layout = DiscLayout(
        media_id="mixed",
        tracks=(
            DiscTrack(number=1, start=SectorAddress(0), end=SectorAddress(750)),
            DiscTrack(number=2, start=SectorAddress(750), end=SectorAddress(1500)),
            DiscTrack(
                number=3,
                start=SectorAddress(data_start),
                end=SectorAddress(data_end),
                kind=TrackKind.DATA,
            ),
        ),
        lead_out=SectorAddress(data_end),
        sessions=(
            DiscSession(1, 1, 2, SectorAddress(1500)),
            DiscSession(2, 3, 3, SectorAddress(data_end)),
        )
        if data_session
        else (),
    )
    disc = Disc(title="Mixed", tracks=[Track(1, "One"), Track(2, "Two")])
    record = record_from_disc(disc, layout, b"")
    assert record.lead_out == 1500
    assert disc_id(lookup_layout(record)) == disc_id(layout)


def test_saved_separate_audio_sessions_are_not_joined() -> None:
    layout = DiscLayout(
        media_id="two audio sessions",
        tracks=(
            DiscTrack(number=1, start=SectorAddress(0), end=SectorAddress(750)),
            DiscTrack(number=2, start=SectorAddress(12900), end=SectorAddress(13650)),
        ),
        lead_out=SectorAddress(13650),
        sessions=(
            DiscSession(1, 1, 1, SectorAddress(750)),
            DiscSession(2, 2, 2, SectorAddress(13650)),
        ),
    )
    disc = Disc(title="Separate", tracks=[Track(1, "One"), Track(2, "Two")])
    with pytest.raises(ValueError, match="separate audio regions"):
        lookup_layout(record_from_disc(disc, layout, b""))
