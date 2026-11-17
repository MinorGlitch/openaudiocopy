"""TAO cleanup keeps exact PCM and all CUE positions, with deliberate selection."""

import os
import tempfile
import wave
from pathlib import Path

import pytest

from openaudiocopy.application.tao_images import inspect_tao, remove_tao_gaps
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.cue.tao import SilenceScan, interval
from openaudiocopy.core.disc_metadata.cdt import encode_cdt
from openaudiocopy.core.disc_metadata.cdtext import DiscTextBlock, TextField
from openaudiocopy.demo.tao_images import (
    EXAMPLE_FRAMES,
    EXAMPLE_GAPS,
    write_tao_example,
)


def read_wave(path: Path) -> bytes:
    with wave.open(str(path), "rb") as audio:
        return audio.readframes(audio.getnframes())


def image(tmp_path: Path, pcm: bytes, cue_text: str) -> Path:
    with wave.open(str(tmp_path / "image.wav"), "wb") as audio:
        audio.setparams((2, 2, 44100, 0, "NONE", ""))
        audio.writeframes(pcm)
    cue = tmp_path / "image.cue"
    cue.write_text('FILE "image.wav" WAVE\n' + cue_text, encoding="utf-8")
    return cue


@pytest.mark.parametrize("size", (1, 17, 512, 8192))
def test_zero_run_crosses_blocks_and_keeps_first_equal_run(size: int) -> None:
    pcm = b"\1\0\0\0" * 17 + b"\0" * (1000 * 4) + b"\1\0\0\0" * 5 + b"\0" * 4000
    scanner = SilenceScan(interval(3, len(pcm) // 4))
    for start in range(0, len(pcm) // 4, size):
        scanner.feed(start, pcm[start * 4 : (start + size) * 4])
    assert scanner.best == interval(17, 1017)


def test_virtual_example_exact_audio_and_adjusted_cue(tmp_path: Path) -> None:
    cancel = CancellationToken()
    cue = write_tao_example(tmp_path, cancel)
    original_cue = cue.read_bytes()
    original_pcm = read_wave(cue.with_suffix(".wav"))
    review = inspect_tao(cue, cancel)
    assert [c.removal for c in review.candidates] == [
        interval(*r) for r in EXAMPLE_GAPS
    ]

    result = remove_tao_gaps(review, (2, 3), tmp_path, cancel)
    expected = (
        original_pcm[: EXAMPLE_GAPS[0][0] * 4]
        + original_pcm[EXAMPLE_GAPS[0][1] * 4 : EXAMPLE_GAPS[1][0] * 4]
        + original_pcm[EXAMPLE_GAPS[1][1] * 4 :]
    )
    assert read_wave(result.files[0]) == expected
    assert result.after.frames == EXAMPLE_FRAMES - 4 * 44100
    parsed = parse_cue(result.files[1].read_bytes())
    assert [t.indices[0].frame for t in parsed.tracks] == [0, 10 * 44100, 24 * 44100]
    assert parsed.album == review.document.album
    assert cue.read_bytes() == original_cue
    assert read_wave(cue.with_suffix(".wav")) == original_pcm


def test_cut_rounds_inward_preserving_nonzero_and_edge_frames(tmp_path: Path) -> None:
    pcm = b"\1\2\3\4" * (4 * 588)
    pcm += b"\0" * (2 * 588 + 5) * 4
    pcm += b"\1\2\3\4" * (4 * 588 - 5)
    cue = image(
        tmp_path,
        pcm,
        "TRACK 01 AUDIO\nINDEX 01 00:00:00\nTRACK 02 AUDIO\nINDEX 01 00:00:06\n",
    )
    review = inspect_tao(cue, CancellationToken())
    assert review.candidates[0].removal == interval(4 * 588, 6 * 588)
    result = remove_tao_gaps(review, (2,), tmp_path, CancellationToken())
    assert read_wave(result.files[0]) == pcm[: 4 * 588 * 4] + pcm[6 * 588 * 4 :]


def test_interior_index_blocks_removal(tmp_path: Path) -> None:
    pcm = b"\1\2\3\4" * (4 * 588) + b"\0" * 4 * 4 * 588 + b"\1\2\3\4" * (4 * 588)
    cue = image(
        tmp_path,
        pcm,
        "TRACK 01 AUDIO\nINDEX 01 00:00:00\nINDEX 02 00:00:05\n"
        "TRACK 02 AUDIO\nINDEX 01 00:00:08\n",
    )
    review = inspect_tao(cue, CancellationToken())
    assert review.candidates[0].removal is None
    assert "INDEX 02" in review.candidates[0].reason
    with pytest.raises(ValueError, match="cannot be removed"):
        remove_tao_gaps(review, (2,), tmp_path, CancellationToken())


def test_no_automatic_removal_and_no_overwrite(tmp_path: Path) -> None:
    cue = write_tao_example(tmp_path, CancellationToken())
    review = inspect_tao(cue, CancellationToken())
    with pytest.raises(ValueError, match="Select at least one"):
        remove_tao_gaps(review, (), tmp_path, CancellationToken())
    target = tmp_path / "TAO example_corrected.cue"
    target.write_text("existing", encoding="utf-8")
    with pytest.raises(FileExistsError):
        remove_tao_gaps(review, (2,), tmp_path, CancellationToken())
    assert target.read_text() == "existing"
    assert not target.with_suffix(".wav").exists()


def test_cancellation_during_render_publishes_nothing(tmp_path: Path) -> None:
    cue = write_tao_example(tmp_path, CancellationToken())
    review = inspect_tao(cue, CancellationToken())
    cancel = CancellationToken()
    with pytest.raises(JobCancelled):
        remove_tao_gaps(
            review, (2,), tmp_path, cancel, lambda _progress: cancel.cancel()
        )
    assert not tuple(tmp_path.glob("*corrected*"))
    assert not tuple(tmp_path.glob(".oac-tao-*"))


def test_changed_pcm_with_restored_mtime_cannot_be_published(tmp_path: Path) -> None:
    cue = write_tao_example(tmp_path, CancellationToken())
    review = inspect_tao(cue, CancellationToken())
    audio = review.source.path
    info = audio.stat()
    with audio.open("r+b") as stream:
        stream.seek(44)
        stream.write(b"\x07\x07\x07\x07")
    os.utime(audio, ns=(info.st_atime_ns, info.st_mtime_ns))
    with pytest.raises(ValueError, match="image changed"):
        remove_tao_gaps(review, (2,), tmp_path, CancellationToken())
    assert not tuple(tmp_path.glob("*corrected*"))


def test_metadata_flags_and_multilanguage_sidecar_remain_exact(tmp_path: Path) -> None:
    cue = write_tao_example(tmp_path, CancellationToken())
    text = cue.read_text()
    text = 'CDTEXTFILE "album.cdt"\nREM COMMENT "Keep this"\n' + text
    text = text.replace(
        '    TITLE "Second passage"',
        '    FLAGS PRE\n    REM COMPOSER "First"\n'
        '    REM COMPOSER "Second"\n    TITLE "Second passage"',
    )
    cue.write_text(text)
    blocks = (
        DiscTextBlock(
            number=0, language=9, encoding=0, fields=(TextField(0, "TITLE", "Album"),)
        ),
        DiscTextBlock(
            number=1,
            language=15,
            encoding=0,
            fields=(TextField(0, "TITLE", "Album FR"),),
        ),
    )
    data = encode_cdt(blocks, (1, 2, 3))
    (tmp_path / "album.cdt").write_bytes(data)
    review = inspect_tao(cue, CancellationToken())
    result = remove_tao_gaps(review, (2, 3), tmp_path, CancellationToken())
    output = result.files[1].read_text(encoding="utf-8-sig")
    assert "FLAGS PRE" in output
    assert 'REM COMPOSER "First"\n    REM COMPOSER "Second"' in output
    assert 'CDTEXTFILE "TAO example_corrected.cdt"' in output
    assert result.files[2].read_bytes() == data


def test_legacy_encoding_can_be_selected(tmp_path: Path) -> None:
    cue = write_tao_example(tmp_path, CancellationToken())
    cue.write_bytes(cue.read_text().replace("First passage", "Café").encode("cp1252"))
    with pytest.raises(ValueError, match="select its text encoding"):
        inspect_tao(cue, CancellationToken())
    review = inspect_tao(cue, CancellationToken(), encoding="cp1252")
    result = remove_tao_gaps(review, (2,), tmp_path, CancellationToken())
    assert "Café" in result.files[1].read_text(encoding="utf-8-sig")


def test_nonsector_image_is_rejected_without_padding(tmp_path: Path) -> None:
    cue = image(tmp_path, b"\1\2\3\4" * 589, "TRACK 01 AUDIO\nINDEX 01 00:00:00\n")
    with pytest.raises(ValueError, match="complete CD sectors"):
        inspect_tao(cue, CancellationToken())


@pytest.mark.parametrize("word", (b"\0\0\1\0", b"\1\0\0\0", b"\xff\xff\xff\xff"))
def test_one_silent_channel_and_quiet_audio_are_not_silence(word: bytes) -> None:
    scanner = SilenceScan(interval(0, 10000))
    scanner.feed(0, word * 10000)
    assert scanner.best is None


def test_boundary_inside_silence_moves_exactly_to_cut_start(tmp_path: Path) -> None:
    pcm = b"\1\2\3\4" * (3 * 588)
    pcm += b"\0" * (4 * 588 * 4)
    pcm += b"\1\2\3\4" * (3 * 588)
    cue = image(
        tmp_path,
        pcm,
        "TRACK 01 AUDIO\nINDEX 01 00:00:00\nTRACK 02 AUDIO\nINDEX 01 00:00:05\n",
    )
    review = inspect_tao(cue, CancellationToken())
    result = remove_tao_gaps(review, (2,), tmp_path, CancellationToken())
    document = parse_cue(result.files[1].read_bytes())
    assert document.tracks[1].indices[0].frame == 3 * 588
    assert read_wave(result.files[0]) == pcm[: 3 * 588 * 4] + pcm[7 * 588 * 4 :]


def test_changed_cue_refuses_publication(tmp_path: Path) -> None:
    cue = write_tao_example(tmp_path, CancellationToken())
    review = inspect_tao(cue, CancellationToken())
    cue.write_text(cue.read_text().replace("00:12:00", "00:13:00"))
    with pytest.raises(ValueError, match="CUE sheet changed"):
        remove_tao_gaps(review, (2,), tmp_path, CancellationToken())
    assert not tuple(tmp_path.glob("*corrected*"))


@pytest.mark.parametrize("quote_all", (False, True))
def test_every_accepted_quoted_address_token_is_rewritten(
    tmp_path: Path, quote_all: bool
) -> None:
    from openaudiocopy.core.cue.parser import cue_tokens

    cue = write_tao_example(tmp_path, CancellationToken())
    text = cue.read_text()
    if quote_all:
        text = (
            "\r\n".join(
                "\t" + "\t".join('"' + token + '"' for token in cue_tokens(line))
                for line in text.splitlines()
            )
            + "\r\n"
        )
    else:
        text = text.replace("00:12:00", '"00:12:00"')
    cue.write_text(text, newline="")
    review = inspect_tao(cue, CancellationToken())
    result = remove_tao_gaps(review, (2, 3), tmp_path, CancellationToken())
    parsed = parse_cue(result.files[1].read_bytes())
    assert parsed.files == (result.files[0].name,)
    assert [t.indices[0].frame for t in parsed.tracks] == [0, 10 * 44100, 24 * 44100]


def test_cleanup_failure_reports_success_separately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cue = write_tao_example(tmp_path, CancellationToken())
    review = inspect_tao(cue, CancellationToken())
    cleanup = tempfile.TemporaryDirectory.cleanup

    def failed_cleanup(self: tempfile.TemporaryDirectory[str]) -> None:
        cleanup(self)
        raise PermissionError("Injected cleanup failure")

    monkeypatch.setattr(tempfile.TemporaryDirectory, "cleanup", failed_cleanup)
    result = remove_tao_gaps(review, (2, 3), tmp_path, CancellationToken())
    assert all(path.is_file() for path in result.files)
    assert len(read_wave(result.files[0])) == result.after.frames * 4
    assert "Injected cleanup failure" in result.notices[0]
