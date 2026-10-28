"""CTDB track CRC evidence without guessing which track caused a disc mismatch."""

import zlib
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.verification import VerificationStatus

from .crc import apply, shift_matrix
from .disc import MAX_OFFSET, STRIDE_FRAMES, CTDBDisc
from .model import CTDBDatabase, CTDBPassResult, CTDBTrackMatch, CTDBTrackResult

# CUEToolsDB.GenerateLog searches this track-CRC offset interval after the
# signature-established offset. TrackCRC uses CTDBCRC's first/last trimming.
TRACK_MAX_OFFSET = 2939


class TrackCRCs:
    """Store CRC prefixes only near track boundaries, independent of album length."""

    def __init__(self, disc: CTDBDisc) -> None:
        self.disc = disc
        self.position = 0
        boundaries = (
            STRIDE_FRAMES,
            *(s * 588 for s in disc.offsets[1:]),
            disc.window_end,
        )
        self.windows = tuple(zip(boundaries, boundaries[1:], strict=False))
        self._shifts = tuple(
            shift_matrix(max(0, end - start) * 4) for start, end in self.windows
        )
        self._invalid = [0] * len(self.windows)
        self._crc = 0
        self._prefix: dict[int, int] = {}
        captures: list[tuple[int, int]] = []
        for boundary in sorted(set(boundaries)):
            start = max(0, boundary - MAX_OFFSET)
            end = min(disc.frames, boundary + MAX_OFFSET)
            if captures and start <= captures[-1][1]:
                captures[-1] = (captures[-1][0], max(end, captures[-1][1]))
            else:
                captures.append((start, end))
        self._captures = tuple(captures)

    def update(self, start: int, pcm: bytes, *, observed: bool) -> None:
        relative = start - self.disc.start_sector * 588
        frames, remainder = divmod(len(pcm), 4)
        end = relative + frames
        if remainder or relative != self.position or end > self.disc.frames:
            raise ValueError(
                "CTDB track audio must be complete frames in canonical order"
            )
        if not observed and frames:
            for index, (first, last) in enumerate(self.windows):
                low = max(-MAX_OFFSET, relative - last + 1)
                high = min(MAX_OFFSET, end - first - 1)
                if low <= high:
                    self._invalid[index] |= ((1 << (high - low + 1)) - 1) << (
                        low + MAX_OFFSET
                    )

        cursor = relative
        for first, last in self._captures:
            low, high = max(cursor, first), min(end, last)
            if low >= high:
                continue
            self._crc = zlib.crc32(
                pcm[(cursor - relative) * 4 : (low - relative) * 4], self._crc
            )
            self._prefix[low] = self._crc
            for frame in range(low, high):
                offset = (frame - relative) * 4
                self._crc = zlib.crc32(pcm[offset : offset + 4], self._crc)
                self._prefix[frame + 1] = self._crc
            cursor = high
        self._crc = zlib.crc32(pcm[(cursor - relative) * 4 :], self._crc)
        self.position = end

    def complete(self, index: int, offset: int) -> bool:
        if not -MAX_OFFSET <= offset <= MAX_OFFSET:
            raise ValueError("CTDB track offset is outside the supported search window")
        start, end = self.windows[index]
        return (
            self.position == self.disc.frames
            and 0 <= start + offset < end + offset <= self.disc.frames
            and not (self._invalid[index] >> (offset + MAX_OFFSET) & 1)
        )

    def crc(self, index: int, offset: int) -> int:
        if not self.complete(index, offset):
            raise ValueError("CTDB track checksum window is incomplete")
        start, end = self.windows[index]
        return self._prefix[end + offset] ^ apply(
            self._shifts[index], self._prefix[start + offset]
        )


def match_tracks(
    audio: TrackCRCs | None,
    database: CTDBDatabase,
    result: CTDBPassResult,
    cancel: CancellationToken,
) -> CTDBPassResult:
    program = {match.entry_id: match for match in result.matches}
    established = {
        alignment.entry_id: alignment.offset_frames
        for alignment in result.comparison_offsets
        if alignment.offset_frames is not None
    }
    tracks = []
    for index, track in enumerate(result.tracks):
        candidates: dict[int, int | None] = {}
        complete = audio is not None
        if audio is not None:
            for offset in range(-TRACK_MAX_OFFSET, TRACK_MAX_OFFSET + 1):
                if offset % 256 == 0:
                    cancel.check()
                if not audio.complete(index, offset):
                    complete = False
                    continue
                crc = audio.crc(index, offset)
                candidates[crc] = None if crc in candidates else offset

        matches = []
        unconfirmed = False
        for entry in database.entries:
            whole = program.get(entry.identifier)
            if whole is not None:
                matches.append(
                    CTDBTrackMatch(
                        entry.identifier,
                        whole.confidence,
                        whole.offset_frames,
                        "program",
                    )
                )
                continue

            if not entry.track_crcs:
                continue
            expected = entry.track_crcs[index]
            offset = established.get(entry.identifier)
            if audio is not None and offset is not None:
                if not audio.complete(index, offset):
                    complete = False
                elif audio.crc(index, offset) == expected:
                    if entry.confidence > 0:
                        matches.append(
                            CTDBTrackMatch(
                                entry.identifier, entry.confidence, offset, "track_crc"
                            )
                        )
                    else:
                        unconfirmed = True
                    continue

            if expected in candidates:
                if entry.confidence == 0:
                    unconfirmed = True
                    continue
                matches.append(
                    CTDBTrackMatch(
                        entry.identifier,
                        entry.confidence,
                        candidates[expected],
                        "track_crc",
                    )
                )
        if matches:
            status = VerificationStatus.VERIFIED
            detail = "Confirmed CTDB program or track checksum evidence"
        elif (
            unconfirmed
            or (audio is not None and not complete)
            or (audio is None and result.status == VerificationStatus.INCOMPLETE)
        ):
            status = VerificationStatus.INCOMPLETE
            detail = "CTDB track coverage or positive-confidence evidence is incomplete"
        elif any(entry.track_crcs for entry in database.entries):
            status = VerificationStatus.MISMATCH
            detail = "No CTDB track checksum matches within the supported offset window"
        else:
            status = VerificationStatus.UNAVAILABLE
            detail = "No independent track checksums are present in the CTDB response"
        tracks.append(CTDBTrackResult(track.number, status, detail, tuple(matches)))
    return replace(result, tracks=tuple(tracks))
