"""Per-pass whole-disc verification using one immutable lookup snapshot."""

from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.verification.lookup import LookupStatus

from .accumulator import CTDBAccumulator
from .disc import MAX_OFFSET, STRIDE_FRAMES, CTDBDisc, disc_geometry, lookup_toc
from .localization import (
    DEFAULT_LOCALIZATION_BUDGET,
    LocalizationBudget,
    RecoveryLoader,
    localize_passes,
)
from .matching import match_disc
from .model import CTDBDatabase, CTDBPassResult, CTDBSnapshot, CTDBTrackResult
from .records import MAX_DATABASE_BYTES, parse_database
from .submission import PlannedSubmission, plan_submissions, recovery_file
from .tracks import TrackCRCs, match_tracks


class CTDBVerifier:
    def __init__(
        self,
        layout: DiscLayout,
        selected: tuple[int, ...],
        passes: tuple[ReadPass, ...],
        *,
        enabled: bool,
        complete_selection: bool = True,
        snapshot: CTDBSnapshot | None = None,
        path: Path | None = None,
        collect: bool = False,
    ) -> None:
        """collect keeps every syndrome and track CRC a submission sends,
        whether or not the database knows the disc."""
        self._results = {
            kind: CTDBPassResult(
                kind=kind, status=VerificationStatus.NOT_RUN, detail="CTDB is disabled"
            )
            for kind in passes
        }
        self._audio: dict[ReadPass, CTDBAccumulator] = {}
        self._track_audio: dict[ReadPass, TrackCRCs] = {}
        self._database: CTDBDatabase | None = None
        self._finished: set[ReadPass] = set()
        self._localized: set[ReadPass] = set()
        self._disc: CTDBDisc | None = None
        self._toc = ""
        # Only a live lookup tells a submission which entries exist.
        self._submittable = False
        if not enabled:
            return

        try:
            disc = disc_geometry(layout)
        except ValueError as error:
            self._set_status(VerificationStatus.UNAVAILABLE, str(error))
            return
        window = SampleRange(
            start=SampleFramePosition(disc.start_sector * 588 + STRIDE_FRAMES),
            end=SampleFramePosition(disc.start_sector * 588 + disc.window_end),
        )
        audio_numbers = tuple(
            t.number for t in layout.tracks if t.kind == TrackKind.AUDIO
        )
        self._results = {
            kind: replace(
                result,
                disc_id=disc.identifier,
                checksum_window=window,
                tracks=tuple(
                    CTDBTrackResult(number, VerificationStatus.NOT_RUN)
                    for number in audio_numbers
                ),
            )
            for kind, result in self._results.items()
        }
        if selected != audio_numbers:
            self._set_status(
                VerificationStatus.INCOMPLETE,
                "CTDB needs every audio track from this disc",
            )
            return

        if not complete_selection:
            self._set_status(
                VerificationStatus.INCOMPLETE,
                "CTDB needs complete audio tracks; the selected range is partial",
            )
            return

        if path is not None:
            if snapshot is not None:
                raise ValueError("Conflicting CTDB verification inputs")
            try:
                with path.open("rb") as stream:
                    database = parse_database(stream.read(MAX_DATABASE_BYTES + 1), disc)
                snapshot = CTDBSnapshot(
                    disc=disc,
                    status=LookupStatus.AVAILABLE,
                    detail="Local CTDB response",
                    database=database,
                )
            except (ValueError, OSError) as error:
                snapshot = CTDBSnapshot(disc, LookupStatus.INVALID, str(error))
        if snapshot is not None and snapshot.disc != disc:
            raise ValueError("CTDB snapshot belongs to another disc")

        self._database = snapshot.database if snapshot else None
        self._disc = disc
        self._submittable = (
            collect
            and path is None
            and snapshot is not None
            and snapshot.status in (LookupStatus.AVAILABLE, LookupStatus.ABSENT)
        )
        if self._submittable:
            try:
                self._toc = lookup_toc(layout)
            except ValueError:
                self._submittable = False
        count = (
            max((len(e.syndrome) for e in self._database.entries), default=0)
            if self._database
            else 0
        )
        if self._submittable:
            count = 16
        self._audio = {kind: CTDBAccumulator(disc, count) for kind in passes}
        if self._submittable or (
            self._database and any(entry.track_crcs for entry in self._database.entries)
        ):
            self._track_audio = {kind: TrackCRCs(disc) for kind in passes}
        self._set_status(
            VerificationStatus.ABSENT
            if snapshot
            and (
                snapshot.status == LookupStatus.ABSENT
                or (self._database is not None and not self._database.entries)
            )
            else VerificationStatus.UNAVAILABLE,
            snapshot.detail if snapshot else "No CTDB database snapshot supplied",
        )
        if self._database:
            self._results = {
                kind: replace(
                    result,
                    source_sha256=self._database.source_sha256,
                    database_entries=len(self._database.entries),
                    total_confidence=sum(e.confidence for e in self._database.entries),
                )
                for kind, result in self._results.items()
            }
        elif snapshot is not None and snapshot.status == LookupStatus.ABSENT:
            self._results = {
                kind: replace(result, database_entries=0)
                for kind, result in self._results.items()
            }

    def _set_status(self, status: VerificationStatus, detail: str) -> None:
        self._results = {
            kind: replace(
                result,
                status=status,
                detail=detail,
                tracks=tuple(
                    replace(track, status=status, detail=detail)
                    for track in result.tracks
                ),
            )
            for kind, result in self._results.items()
        }

    def update(self, kind: ReadPass, start: int, pcm: bytes, observed: bool) -> None:
        if kind in self._audio:
            self._audio[kind].update(start, pcm, observed=observed)
        if kind in self._track_audio:
            self._track_audio[kind].update(start, pcm, observed=observed)

    def finish(self, cancel: CancellationToken) -> None:
        for kind, audio in self._audio.items():
            if kind in self._finished or audio.position != audio.disc.frames:
                continue
            result = self._results[kind]
            if audio.complete(0):
                result = replace(result, crc32=audio.crc(0))
            if self._database is not None and self._database.entries:
                result = match_disc(audio, self._database, result, cancel)
                result = match_tracks(
                    self._track_audio.get(kind), self._database, result, cancel
                )
            self._results[kind] = result
            self._finished.add(kind)

    def skip_pass(self, kind: ReadPass) -> None:
        if kind not in self._audio:
            return
        self._audio.pop(kind)
        self._track_audio.pop(kind, None)
        self._finished.add(kind)
        self._results[kind] = replace(
            self._results[kind],
            status=VerificationStatus.INCOMPLETE,
            detail="A track was skipped; the whole-disc pass is incomplete",
            crc32=None,
            matches=(),
            comparison_offsets=(),
            tracks=tuple(
                replace(track, status=VerificationStatus.INCOMPLETE, matches=())
                for track in self._results[kind].tracks
            ),
        )

    def localize(
        self,
        cancel: CancellationToken,
        loader: RecoveryLoader,
        *,
        budget: LocalizationBudget = DEFAULT_LOCALIZATION_BUDGET,
    ) -> None:
        """Add parity comparison results after the read passes have finished."""
        if self._database is None:
            return
        pending = {
            kind: audio
            for kind, audio in self._audio.items()
            if kind in self._finished and kind not in self._localized
        }
        if not pending:
            return
        self._results.update(
            localize_passes(
                pending,
                self._database,
                {kind: self._results[kind] for kind in pending},
                cancel,
                loader,
                budget,
            )
        )
        self._localized.update(pending)

    def submissions(
        self, kind: ReadPass, cancel: CancellationToken
    ) -> tuple[PlannedSubmission, ...]:
        """What this finished pass would send, or nothing when it cannot."""
        if (
            not self._submittable
            or kind not in self._finished
            or kind not in self._audio
            or kind not in self._track_audio
        ):
            return ()
        entries = self._database.entries if self._database else ()
        return plan_submissions(
            self._audio[kind], self._track_audio[kind], self._toc, entries, cancel
        )

    @property
    def newest_entry(self) -> int:
        """The newest entry the lookup saw; the server refuses stale clients."""
        if self._database is None:
            return 0
        return max((entry.identifier for entry in self._database.entries), default=0)

    @property
    def sectors(self) -> int:
        return self._disc.sectors if self._disc else 0

    def recovery(self, kind: ReadPass, offset: int, npar: int) -> bytes:
        return recovery_file(self._audio[kind], offset, npar)

    def passes_agree(self, first: ReadPass, second: ReadPass) -> bool | None:
        """Whether two finished passes read the same whole-disc audio, or None
        when either pass is missing or incomplete."""
        audio = [self._audio.get(kind) for kind in (first, second)]
        if any(
            item is None or kind not in self._finished or not item.complete(0)
            for item, kind in zip(audio, (first, second), strict=True)
        ):
            return None
        a, b = audio
        assert a is not None and b is not None
        return a.crc(0) == b.crc(0) and a.syndrome(0) == b.syndrome(0)

    def results(self) -> tuple[CTDBPassResult, ...]:
        return tuple(
            replace(
                result,
                status=VerificationStatus.INCOMPLETE,
                detail="The whole-disc CTDB read pass did not finish. " + result.detail,
                tracks=tuple(
                    replace(track, status=VerificationStatus.INCOMPLETE, matches=())
                    for track in result.tracks
                ),
            )
            if kind in self._audio and kind not in self._finished
            else result
            for kind, result in self._results.items()
        )

    def can_assess_repair(self, kind: ReadPass, cancel: CancellationToken) -> bool:
        """Retain audio when a confirmed reference has an observed candidate window.

        Incomplete verification can mean only some comparison offsets lack audio.
        Repair assessment must still verify alignment, every syndrome and the CRC
        at its chosen offset before any output can be changed.
        """
        if (
            kind not in self._finished
            or kind not in self._audio
            or self._results[kind].status == VerificationStatus.VERIFIED
            or self._database is None
            or not any(
                entry.confidence > 0
                and len(entry.syndrome) >= 4
                and len(entry.syndrome) % 2 == 0
                for entry in self._database.entries
            )
        ):
            return False

        audio = self._audio[kind]
        for offset in range(-MAX_OFFSET, MAX_OFFSET + 1):
            if offset % 256 == 0:
                cancel.check()
            if audio.complete(offset):
                return True
        return False
