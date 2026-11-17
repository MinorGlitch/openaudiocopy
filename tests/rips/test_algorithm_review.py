"""Saved-file mapping and correction probes against frozen service fixtures."""

import hashlib
import json
import struct
import zlib
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from fixtures.ctdb.repair.helpers import DISC, ORIGINAL, damage
from mutagen.flac import Picture

from openaudiocopy.application.rips.model import RipInput
from openaudiocopy.application.rips.prepare import prepare_rip
from openaudiocopy.application.rips.repair import stage_repair
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.application.rips.verification import verify_rip
from openaudiocopy.audiofiles import repair as audio_repair
from openaudiocopy.audiofiles.tagging import flac
from openaudiocopy.audiofiles.vorbis import (
    VorbisComments,
    read_comments,
    write_comments,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.core.repair.ctdb.analysis import WordCorrection
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.core.verification.accuraterip.records import parse_database
from openaudiocopy.core.verification.accuraterip.snapshot import AccurateRipSnapshot
from openaudiocopy.core.verification.ctdb.disc import MAX_OFFSET, STRIDE_FRAMES
from openaudiocopy.core.verification.ctdb.model import CTDBSnapshot
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode

from .helpers import client, image, read, wave_file


@pytest.mark.parametrize("arrangement", ("image", "noncompliant", "corrected"))
def test_cue_layouts_match_frozen_accuraterip_v1_and_v2(
    tmp_path: Path, arrangement: str
) -> None:
    fixture = Path(__file__).parents[1] / "fixtures/accuraterip/extraction.json"
    reference = json.loads(fixture.read_text())["discs"][0]
    pcm = b"".join(
        struct.pack("<I", ((0x9E3779B9 * (i + 1)) ^ 0x5A5A5A5A) & 0xFFFFFFFF)
        for i in range(72 * 588)
    )
    assert hashlib.sha256(pcm).hexdigest() == reference["pcm_sha256"]

    if arrangement == "image":
        wave_file(tmp_path / "image.wav", pcm)
        cue_text = (
            'FILE "image.wav" WAVE\n TRACK 01 AUDIO\n  INDEX 01 00:00:00\n'
            " TRACK 02 AUDIO\n  INDEX 00 00:00:22\n  INDEX 01 00:00:24\n"
            " TRACK 03 AUDIO\n  INDEX 00 00:00:46\n  INDEX 01 00:00:48\n"
        )
    else:
        boundaries = (0, 24, 48, 72)
        if arrangement == "corrected":
            boundaries = (0, 22, 46, 72)
        for index, (start, end) in enumerate(
            zip(boundaries, boundaries[1:], strict=False), 1
        ):
            wave_file(tmp_path / f"{index}.wav", pcm[start * 2352 : end * 2352])
        cue_text = 'FILE "1.wav" WAVE\n TRACK 01 AUDIO\n  INDEX 01 00:00:00\n'
        for index in (2, 3):
            if arrangement == "noncompliant":
                cue_text += (
                    f" TRACK {index:02d} AUDIO\n  INDEX 00 00:00:22\n"
                    f'FILE "{index}.wav" WAVE\n  INDEX 01 00:00:00\n'
                )
            else:
                cue_text += (
                    f'FILE "{index}.wav" WAVE\n TRACK {index:02d} AUDIO\n'
                    "  INDEX 00 00:00:00\n  INDEX 01 00:00:02\n"
                )
    cue = tmp_path / "album.cue"
    cue.write_text(cue_text)
    token = CancellationToken()
    plan = prepare_rip(RipInput((cue,)), token)
    assert tuple(track.start for track in plan.layout.tracks) == (0, 24, 48)
    descriptor = disc_id(plan.layout)
    database = parse_database(bytes.fromhex(reference["response_hex"]), descriptor)
    resources = client(tmp_path)
    checked = verify_rip(
        plan,
        AccurateRipProvider(resources),
        CTDBProvider(resources),
        FetchMode.OFFLINE,
        token,
        ar_snapshot=AccurateRipSnapshot(
            descriptor, LookupStatus.AVAILABLE, "Frozen fixture", database
        ),
        ctdb_snapshot=CTDBSnapshot(
            replace(DISC, offsets=(0, 24, 48), sectors=72),
            LookupStatus.ABSENT,
            "Not needed for this AccurateRip test",
        ),
    )
    for track, expected in zip(
        checked.result.tracks, reference["checksums"], strict=True
    ):
        assert track.accuraterip.status == VerificationStatus.VERIFIED
        assert [(m.version, m.checksum) for m in track.accuraterip.matches] == [
            (1, expected["v1"]),
            (2, expected["v2"]),
        ]
        first = (track.number - 1) * 24 * 2352
        last = track.number * 24 * 2352
        assert track.digest.sha256 == hashlib.sha256(pcm[first:last]).hexdigest()


@pytest.mark.parametrize("offset", (-MAX_OFFSET, -1, 0, 1, MAX_OFFSET))
def test_signed_repair_offsets_cover_file_and_window_boundaries(
    tmp_path: Path, offset: int
) -> None:
    if offset < 0:
        clean = ORIGINAL[-offset * 4 :] + bytes(-offset * 4)
    elif offset > 0:
        clean = bytes(offset * 4) + ORIGINAL[: -offset * 4]
    else:
        clean = ORIGINAL

    first_word = (STRIDE_FRAMES + offset) * 2
    last_word = (DISC.window_end + offset) * 2
    file_boundary = 20 * 588 * 2
    words = (first_word, file_boundary - 1, file_boundary, last_word - 1)
    changed = bytearray(clean)
    for word in words:
        changed[word * 2] ^= 0x4B
    # The sample just outside the reference window is deliberately not repairable.
    changed[(first_word - 1) * 2] ^= 0x29
    expected = bytearray(clean)
    expected[(first_word - 1) * 2] ^= 0x29

    paths = (
        wave_file(tmp_path / "1.wav", bytes(changed[: 20 * 2352])),
        wave_file(tmp_path / "2.wav", bytes(changed[20 * 2352 :])),
    )
    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput(paths, tracks_confirmed=True, first_sector=317))
        token = CancellationToken()
        proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
        assert proposal.repair.offset_frames == offset
        assert tuple(c.word for c in proposal.repair.corrections) == tuple(
            word + 317 * 588 * 2 for word in words
        )
        service.apply(identifier, proposal, FetchMode.OFFLINE, token)
        assert b"".join(read(path) for path in paths) == expected
        report = store.record(identifier)["report"]
        assert report["ctdb"]["status"] == VerificationStatus.MISMATCH
        assert (
            report["repair"]["after"]["ctdb"]["status"] == VerificationStatus.VERIFIED
        )


def test_stored_first_pregap_is_preserved_without_entering_the_program(
    tmp_path: Path,
) -> None:
    pregap = bytes.fromhex("aabbccdd") * (8 * 588)
    path = wave_file(tmp_path / "image.wav", pregap + damage())
    cue = tmp_path / "album.cue"
    cue.write_text(
        'FILE "image.wav" WAVE\n TRACK 01 AUDIO\n'
        "  INDEX 00 00:00:00\n  INDEX 01 00:00:08\n"
        " TRACK 02 AUDIO\n  INDEX 00 00:00:26\n  INDEX 01 00:00:28\n"
    )
    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput((cue,), first_sector=317))
        token = CancellationToken()
        proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
        assert proposal.original.plan.layout.tracks[0].start == 325
        assert proposal.original.plan.layout.lead_out == 458
        assert proposal.repair.offset_frames == 0
        service.apply(identifier, proposal, FetchMode.OFFLINE, token)
        assert read(path) == pregap + ORIGINAL


@pytest.mark.parametrize("alteration", ("outside", "xor", "duplicate", "empty"))
def test_altered_corrections_never_produce_validated_replacements(
    tmp_path: Path, alteration: str
) -> None:
    cue = image(tmp_path, damage())
    path = tmp_path / "image.wav"
    before = path.read_bytes()
    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput((cue,)))
        token = CancellationToken()
        proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
        changes = proposal.repair.corrections
        if alteration == "outside":
            changes = (WordCorrection(0, 1),) + changes
        elif alteration == "xor":
            changes = (
                replace(changes[0], xor_value=changes[0].xor_value ^ 1),
            ) + changes[1:]
        elif alteration == "duplicate":
            changes = (changes[0],) + changes
        else:
            changes = ()
        altered = replace(
            proposal, repair=replace(proposal.repair, corrections=changes)
        )
        staging = tmp_path / "staged"
        staging.mkdir()
        with pytest.raises(ValueError):
            stage_repair(
                altered,
                staging,
                service.accuraterip,
                service.ctdb,
                FetchMode.OFFLINE,
                token,
                lambda *_: None,
            )
        assert path.read_bytes() == before


def test_crc_collision_in_other_lanes_fails_recovery_signature_validation(
    tmp_path: Path,
) -> None:
    # These fixed word changes were solved independently with zlib's CRC32.
    # They preserve the whole-window CRC and leave lookup-signature lane zero alone.
    collision = (
        WordCorrection(14002, 1),
        WordCorrection(32002, 0x0D60),
        WordCorrection(32003, 0xDC1C),
    )
    changed = bytearray(ORIGINAL)
    for correction in collision:
        position = correction.word * 2
        value = int.from_bytes(changed[position : position + 2], "little")
        changed[position : position + 2] = (value ^ correction.xor_value).to_bytes(
            2, "little"
        )
    window = slice(STRIDE_FRAMES * 4, DISC.window_end * 4)
    assert zlib.crc32(changed[window]) == zlib.crc32(ORIGINAL[window])
    assert changed != ORIGINAL

    cue = image(tmp_path, damage())
    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput((cue,)))
        token = CancellationToken()
        proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
        changes = tuple(
            sorted(proposal.repair.corrections + collision, key=lambda item: item.word)
        )
        altered = replace(
            proposal, repair=replace(proposal.repair, corrections=changes)
        )
        staging = tmp_path / "staged"
        staging.mkdir()
        with pytest.raises(ValueError, match="recovery-signature"):
            stage_repair(
                altered,
                staging,
                service.accuraterip,
                service.ctdb,
                FetchMode.OFFLINE,
                token,
                lambda *_: None,
            )
        assert read(tmp_path / "image.wav") == damage()


def _flac_file(path: Path, pcm: bytes) -> None:
    token = CancellationToken()
    raw = path.with_suffix(".pcm")
    raw.write_bytes(pcm)
    checksums = PcmChecksums()
    checksums.update(pcm)
    preset = OutputPreset()
    encode_flac(
        raw,
        path,
        checksums.digest(),
        EncoderMetadata(),
        preset,
        resolve_encoder(preset, token),
        token,
        lambda *_: None,
    )

    previous = flac.inspect(path)
    audio = path.read_bytes()[previous.audio_start :]
    comment = VorbisComments(
        b"Independent saved-rip reviewer",
        (
            ("Artist", "One"),
            ("ARTIST", "Two"),
            ("CUSTOM~FIELD", "Retain"),
            ("replaygain_album_gain", "-3 dB"),
            ("R128_TRACK_GAIN", "256"),
        ),
    )
    linked = Picture()
    linked.mime = "-->"
    linked.type = 4
    linked.desc = "Linked back cover"
    linked.data = b"art/Back%20cover.png"
    blocks = [
        (kind, write_comments(comment) if kind == 4 else data)
        for kind, data in flac.blocks(previous.prefix)
    ]
    blocks.extend(((2, b"OACTopaque application data"), (6, linked.write())))
    prefix = b"fLaC" + b"".join(
        bytes((kind | (128 if index == len(blocks) - 1 else 0),))
        + len(data).to_bytes(3, "big")
        + data
        for index, (kind, data) in enumerate(blocks)
    )
    path.write_bytes(prefix + audio)


def test_flac_repair_retains_opaque_blocks_and_linked_artwork_on_every_track(
    tmp_path: Path,
) -> None:
    # Only the first track is damaged. Album gain must still be removed from both.
    pcm = damage((13000,))
    paths = (tmp_path / "1.flac", tmp_path / "2.flac")
    _flac_file(paths[0], pcm[: 20 * 2352])
    _flac_file(paths[1], pcm[20 * 2352 :])
    before = [flac.blocks(flac.inspect(path).prefix) for path in paths]
    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput(paths, tracks_confirmed=True))
        token = CancellationToken()
        proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
        assert len(proposal.repair.corrections) == 1
        service.apply(identifier, proposal, FetchMode.OFFLINE, token)
        assert b"".join(read(path) for path in paths) == ORIGINAL

    for path, original in zip(paths, before, strict=True):
        after = flac.blocks(flac.inspect(path).prefix)
        assert [(k, body) for k, body in after if k not in (0, 3, 4)] == [
            (k, body) for k, body in original if k not in (0, 3, 4)
        ]
        old_comment = read_comments(next(body for k, body in original if k == 4))
        new_comment = read_comments(next(body for k, body in after if k == 4))
        assert old_comment.vendor == new_comment.vendor
        assert new_comment.values == old_comment.values[:3]


def test_final_flac_md5_corruption_is_rejected_after_metadata_restoration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "image.flac"
    _flac_file(path, damage())
    cue = tmp_path / "album.cue"
    cue.write_text(
        'FILE "image.flac" WAVE\n TRACK 01 AUDIO\n INDEX 01 00:00:00\n'
        " TRACK 02 AUDIO\n INDEX 01 00:00:20\n"
    )
    original = path.read_bytes()
    restore_metadata = audio_repair._flac_metadata

    def corrupt_md5(
        source: Path, encoded: Path, destination: Path, cancel: CancellationToken
    ) -> None:
        restore_metadata(source, encoded, destination, cancel)
        payload = bytearray(destination.read_bytes())
        payload[26] ^= 1  # First MD5 byte in the leading STREAMINFO block.
        destination.write_bytes(payload)

    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput((cue,)))
        token = CancellationToken()
        proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
        monkeypatch.setattr(audio_repair, "_flac_metadata", corrupt_md5)
        with pytest.raises(EncoderError, match="MD5"):
            service.apply(identifier, proposal, FetchMode.OFFLINE, token)
        assert path.read_bytes() == original


def test_wave_repair_changes_only_pcm_with_odd_chunks_before_and_after_data(
    tmp_path: Path,
) -> None:
    path = wave_file(tmp_path / "image.WAVE", damage())
    raw = path.read_bytes()
    before_data = b"JUNK" + struct.pack("<I", 3) + b"abc\0"
    after_data = b"LIST" + struct.pack("<I", 5) + b"INFOx\0"
    payload = raw[:36] + before_data + raw[36:] + after_data
    original = payload[:4] + struct.pack("<I", len(payload) - 8) + payload[8:]
    path.write_bytes(original)
    cue = tmp_path / "album.cue"
    cue.write_text(
        'FILE "image.WAVE" WAVE\n TRACK 01 AUDIO\n INDEX 01 00:00:00\n'
        " TRACK 02 AUDIO\n INDEX 01 00:00:20\n"
    )
    with closing(RipStore(tmp_path / "jobs.sqlite3")) as store:
        service = RipService(store, client(tmp_path))
        identifier = store.add(RipInput((cue,)))
        token = CancellationToken()
        proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
        service.apply(identifier, proposal, FetchMode.OFFLINE, token)

    audio_start = 44 + len(before_data)
    assert path.read_bytes() == (
        original[:audio_start] + ORIGINAL + original[audio_start + len(ORIGINAL) :]
    )
    assert read(path) == ORIGINAL
