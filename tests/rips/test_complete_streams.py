"""Whole-file validation must finish before saved track results are accepted."""

import hashlib
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from fixtures.ctdb.repair.helpers import ORIGINAL

from openaudiocopy.application.rips.model import RipInput
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.external.resources import FetchMode

from .helpers import client, wave_file
from .test_algorithm_review import _flac_file


def album_cue(path: Path, audio: Path, pregap: int = 0) -> Path:
    indices = ""
    if pregap:
        indices = "  INDEX 00 00:00:00\n"
    path.write_text(
        f'FILE "{audio.name}" WAVE\n TRACK 01 AUDIO\n'
        f"{indices}  INDEX 01 00:00:{pregap:02d}\n"
        f" TRACK 02 AUDIO\n  INDEX 01 00:00:{pregap + 20:02d}\n"
    )
    return path


@pytest.mark.parametrize("extra_frames", [1, 588])
@pytest.mark.parametrize("operation", ["verify", "assess"])
def test_understated_flac_length_cannot_verify_or_start_repair(
    tmp_path: Path, extra_frames: int, operation: str
) -> None:
    audio = tmp_path / "image.flac"
    _flac_file(audio, ORIGINAL + bytes.fromhex("12345678") * extra_frames)
    payload = bytearray(audio.read_bytes())
    packed = int.from_bytes(payload[18:26], "big")
    payload[18:26] = ((packed & ~((1 << 36) - 1)) | (len(ORIGINAL) // 4)).to_bytes(
        8, "big"
    )
    audio.write_bytes(payload)
    cue = album_cue(tmp_path / "album.cue", audio)

    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput((cue,)))
        with pytest.raises(ValueError, match="exceeds the requested range"):
            if operation == "verify":
                service.check(identifier, FetchMode.ONLINE, CancellationToken())
            else:
                service.assess(identifier, 42, FetchMode.ONLINE, CancellationToken())

        record = store.record(identifier)
        assert record["status"] == "Needs attention"
        assert record["report"] is None
        assert not record.get("references")
        assert audio.read_bytes() == payload
        assert not list(tmp_path.glob(".oac-rip-repair-*"))


def test_multitrack_flac_md5_is_checked_even_with_a_stored_pregap(
    tmp_path: Path,
) -> None:
    audio = tmp_path / "image.flac"
    _flac_file(audio, bytes(8 * 2352) + ORIGINAL)
    payload = bytearray(audio.read_bytes())
    payload[26] ^= 1  # STREAMINFO MD5; decoded PCM still matches the database.
    audio.write_bytes(payload)
    cue = album_cue(tmp_path / "album.cue", audio, pregap=8)

    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput((cue,)))
        with pytest.raises(EncoderError, match="MD5"):
            service.check(identifier, FetchMode.ONLINE, CancellationToken())

        assert store.record(identifier)["report"] is None
        assert audio.read_bytes() == payload


@pytest.mark.parametrize("extension", [".wav", ".flac"])
@pytest.mark.parametrize("block_frames", [1, 587, 8192])
def test_complete_stream_routes_tracks_without_checksum_or_progress_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extension: str,
    block_frames: int,
) -> None:
    audio = tmp_path / f"image{extension}"
    pcm = bytes.fromhex("aabbccdd") * (8 * 588) + ORIGINAL
    if extension == ".flac":
        _flac_file(audio, pcm)
    else:
        wave_file(audio, pcm)
    before = audio.read_bytes()
    cue = album_cue(tmp_path / "album.cue", audio, pregap=8)
    original_stream = FileSource.stream
    requests: list[tuple[SampleRange, ...]] = []
    progress_values = []

    def stream(
        source: FileSource,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        requests.append(ranges)

        def fragmented(block: bytes) -> None:
            for offset in range(0, len(block), block_frames * 4):
                consume(block[offset : offset + block_frames * 4])

        original_stream(source, ranges, cancel, fragmented)

    def progress(stage: str, done: int, total: int) -> None:
        if stage.startswith("Verifying"):
            progress_values.append((done, total))

    monkeypatch.setattr(FileSource, "stream", stream)
    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput((cue,)))
        checked = service.check(
            identifier, FetchMode.ONLINE, CancellationToken(), progress
        )
        assert checked is not None
        assert checked.result.ctdb.status == "Verified"
        assert tuple(t.digest.sha256 for t in checked.result.tracks) == tuple(
            hashlib.sha256(data).hexdigest()
            for data in (ORIGINAL[: 20 * 2352], ORIGINAL[20 * 2352 :])
        )

    assert len(requests) == 1
    assert len(requests[0]) == 1
    assert requests[0][0].start == 0
    assert requests[0][0].end == len(pcm) // 4
    assert progress_values == sorted(progress_values)
    assert progress_values[-1] == (len(pcm) // 4, len(pcm) // 4)
    assert audio.read_bytes() == before


def test_cancellation_during_pregap_decoding_keeps_the_job_resumable(
    tmp_path: Path,
) -> None:
    audio = tmp_path / "image.flac"
    _flac_file(audio, bytes(30 * 2352) + ORIGINAL)
    before = audio.read_bytes()
    cue = album_cue(tmp_path / "album.cue", audio, pregap=30)
    token = CancellationToken()

    def cancel_while_reading(stage: str, done: int, total: int) -> None:
        if stage.startswith("Verifying"):
            token.cancel()

    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput((cue,)))
        with pytest.raises(JobCancelled):
            service.check(identifier, FetchMode.ONLINE, token, cancel_while_reading)
        assert store.record(identifier)["status"] == "Cancelled"
        assert store.record(identifier)["report"] is None
        assert audio.read_bytes() == before

        checked = service.check(identifier, FetchMode.OFFLINE, CancellationToken())
        assert checked is not None
        assert checked.result.ctdb.status == "Verified"
