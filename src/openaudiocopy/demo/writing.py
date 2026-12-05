"""A file-backed recorder exercises the real preparation and read-back services."""

import hashlib
import wave
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import BinaryIO
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    AudioDrive,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.models.disc import (
    DiscLayout,
    DiscSession,
    DiscTrack,
    DriveInfo,
    TrackIndex,
)
from openaudiocopy.core.models.emphasis import DiscEmphasis
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.writing.devices import (
    CapacityTest,
    DiscStatus,
    MediaDetails,
    PreparedDisc,
    Progress,
    Recorder,
    RecorderFailure,
    WritableMedia,
    WriteCapabilities,
    WriteCompletion,
    WriteCompletionAction,
    WriteOptions,
    WriteProgress,
    WriteStage,
    check_media,
)
from openaudiocopy.core.writing.model import WritePlan
from openaudiocopy.devices.writing.native import NativeWriter

from .audio import AlbumPcm
from .catalog import TITLES, Album

SPEED_REFUSED = "Writing speed refused"
FEATURES_UNDETERMINED = "Features not determined"
# The recorder accepts the selected speed but writes this disc at 10x.
SPEED_LOWERED = "Writes slower than selected"
# The disc is written correctly; the first read of one passage fails.
READ_GLITCH = "One bad read on read-back"
CONDITIONS = (
    "Blank CD-RW",
    "Read-back mismatch",
    "Write failure",
    "Insufficient capacity",
    SPEED_REFUSED,
    FEATURES_UNDETERMINED,
    SPEED_LOWERED,
    READ_GLITCH,
)
# The byte of the recorded session the damage conditions change: inside the
# first track, past its two-second pregap.
DAMAGED_BYTE = 150 * 2352 + 1000
# The speed the SPEED_LOWERED recorder writes at, in kB/s (10x).
LOWERED_KBPS = 1764

type Pace = Callable[[float, CancellationToken], None]


def _wait(seconds: float, cancel: CancellationToken) -> None:
    cancel.wait(seconds)


REPORTED_FEATURES = WriteCapabilities(
    cd_text=True,
    codes=True,
    indices=True,
    recorded_pregaps=True,
    negative_prefix=False,
    simulation=True,
    capacity_test=True,
    overburn=True,
    short_tracks=True,
    leave_open=True,
    append_session=True,
    first_track_number=True,
)
# A synthetic disc identity: the ATIP lead-in of no real manufacturer.
BLANK_DISC = MediaDetails(
    status=DiscStatus.EMPTY,
    used=0,
    disc_type="CD-DA or CD-ROM",
    atip_lead_in="97:00:00",
    manufacturer="OpenAudioCopy virtual disc",
)
NOMINAL_SECTORS = 360000
# How far past its nominal capacity the virtual disc accepts a simulated write.
OVERBURN_SECTORS = 7500

# A recorder that reports its write mode but nothing about CD-Text or codes.
UNDETERMINED_FEATURES = replace(REPORTED_FEATURES, cd_text=None, codes=None)

LATE_CANCEL = (
    "Cancellation arrived after all audio had been written; "
    "the recorder finished the disc."
)


def _layout(plans: list[WritePlan], identity: str) -> DiscLayout:
    """The table of contents of every session written so far."""
    tracks = [track for plan in plans for track in _session_tracks(plan)]
    sessions = tuple(
        DiscSession(
            plan.session.number,
            plan.tracks[0].number,
            plan.last_track,
            SectorAddress(plan.lead_out),
        )
        for plan in plans
    )
    return DiscLayout(
        identity, tuple(tracks), SectorAddress(plans[-1].lead_out), sessions
    )


def _session_tracks(plan: WritePlan) -> list[DiscTrack]:
    tracks = []
    for index, track in enumerate(plan.tracks):
        end = (
            plan.tracks[index + 1].index_one
            if index + 1 < len(plan.tracks)
            else plan.lead_out
        )
        indices = []
        if track.start < track.index_one:
            indices.append(TrackIndex(0, SectorAddress(track.start)))
        indices.append(TrackIndex(1, SectorAddress(track.index_one)))
        indices.extend(
            TrackIndex(n, SectorAddress(p)) for n, p in enumerate(track.indices, 2)
        )
        tracks.append(
            DiscTrack(
                number=track.number,
                start=SectorAddress(track.index_one),
                end=SectorAddress(end),
                indices=tuple(indices),
                emphasis=DiscEmphasis(toc=track.metadata.pre_emphasis),
                copy_permitted=track.metadata.copy_permitted,
            )
        )
    return tracks


def _written_details(
    before: MediaDetails, plan: WritePlan, options: WriteOptions
) -> MediaDetails:
    """The disc after a session: closed, or left open for the next one."""
    if not options.leave_open:
        return replace(
            before,
            status=DiscStatus.FINISHED,
            used=plan.lead_out,
            sessions=0,
            last_track=0,
            next_lead_in=None,
        )
    return replace(
        before,
        status=DiscStatus.OPEN_SESSION,
        used=plan.lead_out,
        sessions=plan.session.number,
        last_track=plan.last_track,
        next_lead_in=plan.lead_out + plan.session.lead_out_sectors,
    )


class RecordedDrive:
    def __init__(
        self, owner: VirtualWriter, plans: list[WritePlan], identity: str
    ) -> None:
        self.owner = owner
        self.plans = tuple(plans)
        self.info = DriveInfo(owner.recorder.identifier, owner.recorder.name, True)
        self.layout = _layout(plans, identity)

    @property
    def insertion_generation(self) -> str:
        return self.layout.media_id

    @contextmanager
    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Iterator[ReadSession]:
        token = cancel or CancellationToken()
        token.check()
        with self.owner.reserve(self.info.identifier, token):
            if (
                media_id != self.owner.media.generation
                or media_id != self.layout.media_id
            ):
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "The recorded virtual disc changed"
                )
            session = _RecordedSession(self)
            try:
                yield session
            finally:
                session.closed = True


class _RecordedSession:
    def __init__(self, drive: RecordedDrive) -> None:
        self.drive = drive
        self.layout = drive.layout
        self.closed = False

    def _session(self, start: int, end: int) -> int:
        """The session holding sectors start..end; a read stays in one."""
        for index, plan in enumerate(self.drive.plans):
            if plan.session.program <= start and end <= plan.lead_out:
                return index
        raise DeviceError(
            DeviceErrorCode.OUT_OF_RANGE, "Read outside the virtual recording"
        )

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        cancel.check()
        if self.closed:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "The read session is closed")
        if c2 or bypass_cache:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Recorded image has no C2 or cache commands",
            )
        if count <= 0:
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Read outside the virtual recording"
            )
        index = self._session(start, start + count)
        plan = self.drive.plans[index]
        owner = self.drive.owner
        position = (start - plan.session.program) * 588 - owner.read_correction
        frames = count * 588
        leading = min(frames, max(0, -position))
        available = max(
            0,
            min(
                frames - leading,
                (plan.lead_out - plan.session.program) * 588 - max(0, position),
            ),
        )
        observed = owner.recorded(max(0, position) * 4, available * 4, session=index)
        if len(observed) != available * 4:
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Virtual recording is truncated"
            )
        pcm = bytes(leading * 4) + observed
        # One bad read, as dust gives: this read only, the disc is intact.
        glitch = DAMAGED_BYTE - max(0, position) * 4
        if owner.read_glitch and index == 0 and 0 <= glitch < len(observed):
            owner.read_glitch = False
            changed = bytearray(pcm)
            changed[leading * 4 + glitch] ^= 1
            pcm = bytes(changed)
        # The virtual recorder declares silence beyond its generated physical
        # image. A read offset changes address mapping, never the stored PCM.
        if owner.read_correction:
            pcm += bytes(frames * 4 - len(pcm))
        if len(pcm) != count * 2352:
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Virtual recording is truncated"
            )
        return ReadBlock(self.layout.media_id, start, pcm)

    def read_edge(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        cancel.check()
        if self.closed:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "The read session is closed")
        if c2 or bypass_cache:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Unsupported read option")
        plans = self.drive.plans
        session = next(
            (
                plan
                for plan in plans
                if plan.session.program <= start < plan.lead_out + 75
            ),
            None,
        )
        if count <= 0 or session is None or start + count > session.lead_out + 75:
            raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Read outside disc edges")

        # The written image contains the physical prefix. The simulated lead-out
        # supplies silence, just as the raw writer's lead-out generator does.
        available = max(0, min(count, session.lead_out - start))
        pcm = b""
        if available:
            pcm = self.read(start, SectorCount(available), cancel).pcm
        return ReadBlock(
            self.layout.media_id, start, pcm + bytes((count - available) * 2352)
        )


class VirtualWriter:
    def __init__(
        self,
        root: Path,
        *,
        identifier: str = "virtual:recorder",
        write_shift: int = 0,
        read_correction: int = 0,
    ) -> None:
        if any(
            type(n) is not int or abs(n) > 11760 for n in (write_shift, read_correction)
        ):
            raise ValueError("Virtual recorder offsets exceed the test window")
        self.write_shift = write_shift
        self.read_correction = read_correction
        root.mkdir(parents=True, exist_ok=True)
        self._storage = TemporaryDirectory(
            prefix="recorder-", dir=root, ignore_cleanup_errors=True
        )
        self.root = root
        # The written disc: a list of chunks, each stored once however often
        # it recurs. EAC's offset test CD repeats one block for half an hour.
        self.path = Path(self._storage.name) / "recorded-disc.chunks"
        self.recorder = Recorder(identifier, "Virtual CD recorder")
        self.lock = Lock()
        self.media = WritableMedia(
            self.recorder,
            uuid4().hex,
            "CD-RW",
            True,
            True,
            NOMINAL_SECTORS,
            (706, 1411, 2822),
            REPORTED_FEATURES,
            BLANK_DISC,
        )
        self.condition = CONDITIONS[0]
        # Waits the virtual recorder's own time; tests replace it with a clock.
        self.pace: Pace = _wait
        # READ_GLITCH: the next read of the damaged passage fails once.
        self.read_glitch = False
        # The sessions written to the inserted disc.
        self.sessions: list[WritePlan] = []
        self.tray_open = False

    @contextmanager
    def reserve(self, identifier: str, cancel: CancellationToken) -> Iterator[None]:
        cancel.check()
        if identifier != self.recorder.identifier:
            raise ValueError("Unknown virtual recorder")
        if not self.lock.acquire(blocking=False):
            raise DeviceError(DeviceErrorCode.BUSY, "Virtual recorder is in use")
        try:
            yield
        finally:
            self.lock.release()

    def insert(self, condition: str, cancel: CancellationToken) -> None:
        if condition not in CONDITIONS:
            raise ValueError("Unknown recording condition")
        with self.reserve(self.recorder.identifier, cancel):
            self.root.mkdir(parents=True, exist_ok=True)
            for index in range(len(self.sessions)):
                self._session_path(index).unlink(missing_ok=True)
            self.sessions = []
            self.tray_open = False
            self.condition = condition
            capabilities = REPORTED_FEATURES
            if condition == FEATURES_UNDETERMINED:
                capabilities = UNDETERMINED_FEATURES
            self.media = replace(
                self.media,
                generation=uuid4().hex,
                blank=True,
                capacity=1 if condition == CONDITIONS[3] else NOMINAL_SECTORS,
                capabilities=capabilities,
                details=BLANK_DISC,
            )

    def discover(self, cancel: CancellationToken) -> tuple[Recorder, ...]:
        cancel.check()
        return (self.recorder,)

    def _session_path(self, index: int) -> Path:
        if index == 0:
            return self.path
        return self.path.with_name(f"recorded-session-{index + 1}.chunks")

    def recorded(self, start: int, size: int, *, session: int = 0) -> bytes:
        """Bytes of a written session, from its first track's pregap."""
        # The list is read each time: a removed disc must stop reading.
        chunks = self._session_path(session).read_text().split()
        store = self.path.with_name("chunks")
        result = bytearray()
        index = start // CHUNK_BYTES
        skip = start - index * CHUNK_BYTES
        while len(result) < size and index < len(chunks):
            chunk = (store / chunks[index]).read_bytes()
            result += chunk[skip : skip + size - len(result)]
            index += 1
            skip = 0
        return bytes(result)

    def flip_recorded_byte(self, position: int) -> None:
        """Change one byte of the written disc, as a scratch would."""
        chunks = self.path.read_text().split()
        store = self.path.with_name("chunks")
        index, within = divmod(position, CHUNK_BYTES)
        chunk = bytearray((store / chunks[index]).read_bytes())
        chunk[within] ^= 1
        name = hashlib.blake2b(chunk, digest_size=16).hexdigest()
        (store / name).write_bytes(chunk)
        chunks[index] = name
        self.path.write_text("".join(f"{item}\n" for item in chunks))

    def recorded_bytes(self) -> bytes:
        """The whole written disc, for comparisons in tests."""
        chunks = self.path.read_text().split()
        return self.recorded(0, len(chunks) * CHUNK_BYTES)

    def inspect(self, recorder: Recorder, cancel: CancellationToken) -> WritableMedia:
        cancel.check()
        if recorder.identifier != self.recorder.identifier:
            raise ValueError("Unknown virtual recorder")
        if self.tray_open:
            raise DeviceError(DeviceErrorCode.NO_MEDIA, "Virtual recorder tray is open")
        return self.media

    def write(
        self,
        media: WritableMedia,
        disc: PreparedDisc,
        options: WriteOptions,
        cancel: CancellationToken,
        progress: Progress,
    ) -> WriteCompletion:
        if media != self.media:
            raise ValueError("The virtual medium changed")
        check_media(media, disc.plan, options)
        NativeWriter().validate(disc, options, cancel)
        self.root.mkdir(parents=True, exist_ok=True)
        working = self.path.with_name("pending-disc.chunks")
        warnings = []
        plan = disc.plan
        diagnostics = [
            f"NOTE virtual: writing session {plan.session.number}, "
            f"{plan.lead_out - plan.session.program} sectors"
        ]
        if self.condition == SPEED_REFUSED and options.speed_kbps:
            refusal = (
                "SCSI error condition on command BBh SET CD SPEED: "
                "[5 24 00] Illegal request. Invalid field in cdb."
            )
            diagnostics.append(f"DEBUG virtual: {refusal}")
            warnings.append(
                "The recorder did not accept the writing speed and will choose "
                f"its own. {refusal}"
            )
        damaged = (
            DAMAGED_BYTE
            if self.condition == CONDITIONS[1] and not options.simulate
            else None
        )
        # A real recorder's time: writing at 10x when it lowers the speed.
        paced = self.condition == SPEED_LOWERED and options.speed_kbps > LOWERED_KBPS
        self.read_glitch = self.condition == READ_GLITCH and not options.simulate
        try:
            with disc.written_pcm.open("rb") as source, working.open("wb") as output:
                done = 0
                size = disc.plan.frames * 4
                shift = self.write_shift * 4
                source.seek(max(0, -shift))
                chunks = _ChunkWriter(output, self.path.with_name("chunks"))
                # Past its overburn capacity the virtual disc refuses more audio.
                limit = (
                    media.capacity + OVERBURN_SECTORS - plan.session.program
                ) * 2352
                while done < size:
                    cancel.check()
                    if done >= limit:
                        diagnostics.append(
                            "FATAL virtual: SCSI error on write: "
                            "[5 21 00] Illegal request. "
                            "Logical block address out of range."
                        )
                        raise RecorderFailure(
                            "The disc is full: the audio does not fit even past "
                            "its nominal capacity",
                            tuple(diagnostics),
                        )
                    count = min(65536, size - done, limit - done)
                    if done < shift:
                        block = bytes(min(count, shift - done))
                    else:
                        available = min(count, max(0, size - source.tell()))
                        block = source.read(available)
                        if len(block) != available:
                            raise ValueError("Prepared virtual disc audio is truncated")
                        block += bytes(count - available)
                    if self.condition == CONDITIONS[2] and done:
                        diagnostics.append(
                            "FATAL virtual: SCSI error on write: "
                            "[3 0C 00] Medium error. Write error."
                        )
                        raise RecorderFailure(
                            "Virtual recorder write failed", tuple(diagnostics)
                        )
                    if damaged is not None and done <= damaged < done + len(block):
                        block = bytearray(block)
                        block[damaged - done] ^= 1
                        block = bytes(block)
                    chunks.write(block)
                    done += len(block)
                    if paced:
                        self.pace(len(block) / (LOWERED_KBPS * 1000), cancel)
                    # The virtual recorder is never short of data: its buffer
                    # stays full, as a recorder fed fast enough reports it.
                    progress(
                        WriteProgress(
                            WriteStage.WRITING,
                            done,
                            disc.plan.frames * 4,
                            buffer=100,
                        )
                    )
                chunks.close()
            cancel.check()
            progress(WriteProgress(WriteStage.FINALIZING))

            # As with a real recorder, closing a disc whose audio is all written
            # is not interrupted: the disc is complete, and the result says so.
            if cancel.cancelled:
                warnings.append(LATE_CANCEL)
            if not options.simulate:
                working.replace(self._session_path(len(self.sessions)))
                self.sessions.append(plan)
                self.media = replace(
                    self.media,
                    generation=uuid4().hex,
                    blank=False,
                    details=_written_details(self.media.details, plan, options),
                )
            return WriteCompletion(
                generation=self.media.generation,
                warnings=tuple(warnings),
                diagnostics=tuple(diagnostics),
            )
        finally:
            working.unlink(missing_ok=True)

    def erase(
        self,
        media: WritableMedia,
        cancel: CancellationToken,
        progress: Progress,
        *,
        quick: bool,
    ) -> None:
        cancel.check()
        if media != self.media or not media.erasable:
            raise ValueError("The virtual medium changed or cannot be erased")

        # Once started, an erase runs to its end; a later cancel does not stop it.
        progress(WriteProgress(WriteStage.ERASING))
        self.path.unlink(missing_ok=True)
        self.sessions = []
        self.media = replace(
            self.media, generation=uuid4().hex, blank=True, details=BLANK_DISC
        )

    def test_capacity(
        self,
        media: WritableMedia,
        sectors: int,
        speed_kbps: int,
        cancel: CancellationToken,
        progress: Progress,
    ) -> CapacityTest:
        """A simulated write that the virtual disc accepts up to its overburn
        limit. Nothing is recorded."""
        del speed_kbps
        cancel.check()
        if media != self.media:
            raise ValueError("The virtual medium changed")
        if not media.blank:
            raise ValueError("Insert a blank CD-R or CD-RW to test its capacity")

        limit = media.capacity + OVERBURN_SECTORS
        reached = 0
        step = max(1, sectors // 50)
        while reached < min(sectors, limit):
            cancel.check()
            reached = min(reached + step, sectors, limit)
            progress(WriteProgress(WriteStage.TESTING_CAPACITY, reached, sectors))
        return CapacityTest(
            nominal=media.capacity,
            tested=sectors,
            reached=reached,
            completed=reached >= sectors,
        )

    def load(self, identifier: str, cancel: CancellationToken) -> AudioDrive:
        cancel.check()
        if (
            identifier != self.recorder.identifier
            or not self.sessions
            or self.media.blank
            or self.tray_open
        ):
            raise ValueError("No recorded virtual disc")
        return RecordedDrive(self, self.sessions, self.media.generation)

    def finish(
        self,
        identifier: str,
        generation: str,
        action: WriteCompletionAction,
        cancel: CancellationToken,
    ) -> None:
        if action == WriteCompletionAction.LEAVE:
            return
        with self.reserve(identifier, cancel):
            if self.tray_open or generation != self.media.generation:
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "CD was removed or replaced"
                )
            self.tray_open = True
            self.media = replace(self.media, generation=uuid4().hex)
            if action == WriteCompletionAction.RELOAD:
                cancel.check()
                self.tray_open = False

    def close_tray(self, identifier: str, cancel: CancellationToken) -> None:
        with self.reserve(identifier, cancel):
            self.tray_open = False


def album_files(
    album: Album, directory: Path, cancel: CancellationToken
) -> tuple[Path, ...]:
    """Generate bounded PCM blocks for either the full or short demo album."""
    directory.mkdir(parents=True, exist_ok=True)
    source = AlbumPcm(album.layout)
    paths = []
    for index, seconds in enumerate(album.seconds):
        path = directory / f"{index + 1:02d} - {TITLES[index]}.wav"
        temporary = path.with_suffix(".tmp")
        try:
            with wave.open(str(temporary), "wb") as output:
                output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                first = album.layout.tracks[index].start * 588
                for position in range(0, seconds * 44100, 16384):
                    cancel.check()
                    count = min(16384, seconds * 44100 - position)
                    output.writeframesraw(
                        source.read(
                            SampleFramePosition(first + position),
                            SampleFrameCount(count),
                        )
                    )
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        paths.append(path)
    return tuple(paths)


# Sixteen of EAC's 26-sector test blocks, so that its test CD repeats whole
# chunks.
CHUNK_BYTES = 16 * 26 * 2352


class _ChunkWriter:
    """Lists the disc's chunks by content and stores each new one once."""

    def __init__(self, output: BinaryIO, store: Path) -> None:
        self.output = output
        self.store = store
        store.mkdir(exist_ok=True)
        self.pending = bytearray()

    def write(self, block: bytes) -> None:
        self.pending += block
        while len(self.pending) >= CHUNK_BYTES:
            self._flush(bytes(self.pending[:CHUNK_BYTES]))
            del self.pending[:CHUNK_BYTES]

    def close(self) -> None:
        if self.pending:
            self._flush(bytes(self.pending))
            self.pending.clear()

    def _flush(self, chunk: bytes) -> None:
        name = hashlib.blake2b(chunk, digest_size=16).hexdigest()
        path = self.store / name
        if not path.exists():
            path.write_bytes(chunk)
        self.output.write(name.encode() + b"\n")
