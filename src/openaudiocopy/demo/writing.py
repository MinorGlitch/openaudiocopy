"""A file-backed recorder exercises the real preparation and read-back services."""

import hashlib
import wave
from collections.abc import Iterator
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
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo, TrackIndex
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
CONDITIONS = (
    "Blank CD-RW",
    "Read-back mismatch",
    "Write failure",
    "Insufficient capacity",
    SPEED_REFUSED,
    FEATURES_UNDETERMINED,
)

REPORTED_FEATURES = WriteCapabilities(
    cd_text=True,
    codes=True,
    indices=True,
    recorded_pregaps=True,
    negative_prefix=False,
    simulation=True,
    capacity_test=True,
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


def _layout(plan: WritePlan, identity: str) -> DiscLayout:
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
    return DiscLayout(identity, tuple(tracks), SectorAddress(plan.lead_out))


class RecordedDrive:
    def __init__(self, owner: VirtualWriter, plan: WritePlan, identity: str) -> None:
        self.owner = owner
        self.info = DriveInfo(owner.recorder.identifier, owner.recorder.name, True)
        self.layout = _layout(plan, identity)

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
        if count <= 0 or start < -150 or start + count > self.layout.lead_out:
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Read outside the virtual recording"
            )
        owner = self.drive.owner
        position = (start + 150) * 588 - owner.read_correction
        frames = count * 588
        leading = min(frames, max(0, -position))
        available = max(
            0,
            min(
                frames - leading, (self.layout.lead_out + 150) * 588 - max(0, position)
            ),
        )
        observed = owner.recorded(max(0, position) * 4, available * 4)
        if len(observed) != available * 4:
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Virtual recording is truncated"
            )
        pcm = bytes(leading * 4) + observed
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
        if count <= 0 or start < -150 or start + count > self.layout.lead_out + 75:
            raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Read outside disc edges")

        # The written image contains the physical prefix. The simulated lead-out
        # supplies silence, just as the raw writer's lead-out generator does.
        available = max(0, min(count, self.layout.lead_out - start))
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
        self.plan: WritePlan | None = None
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
            self.path.unlink(missing_ok=True)
            self.plan = None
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

    def recorded(self, start: int, size: int) -> bytes:
        """Bytes of the written disc, from its first pregap sector."""
        # The list is read each time: a removed disc must stop reading.
        chunks = self.path.read_text().split()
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
        diagnostics = [f"NOTE virtual: writing {disc.plan.lead_out + 150} sectors"]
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
            150 * 2352 + 1000
            if self.condition == CONDITIONS[1] and not options.simulate
            else None
        )
        try:
            with disc.written_pcm.open("rb") as source, working.open("wb") as output:
                done = 0
                size = disc.plan.frames * 4
                shift = self.write_shift * 4
                source.seek(max(0, -shift))
                chunks = _ChunkWriter(output, self.path.with_name("chunks"))
                while done < size:
                    cancel.check()
                    count = min(65536, size - done)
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
                    progress(
                        WriteProgress(WriteStage.WRITING, done, disc.plan.frames * 4)
                    )
                chunks.close()
            cancel.check()
            progress(WriteProgress(WriteStage.FINALIZING))

            # As with a real recorder, closing a disc whose audio is all written
            # is not interrupted: the disc is complete, and the result says so.
            if cancel.cancelled:
                warnings.append(LATE_CANCEL)
            if not options.simulate:
                working.replace(self.path)
                self.plan = disc.plan
                self.media = replace(
                    self.media,
                    generation=uuid4().hex,
                    blank=False,
                    details=replace(
                        self.media.details,
                        status=DiscStatus.FINISHED,
                        used=disc.plan.lead_out,
                    ),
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
        self.plan = None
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
            or self.plan is None
            or self.media.blank
            or self.tray_open
        ):
            raise ValueError("No recorded virtual disc")
        return RecordedDrive(self, self.plan, self.media.generation)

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
