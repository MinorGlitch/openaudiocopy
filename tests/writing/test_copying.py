import json
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.writing import wave_file

from openaudiocopy.application.writing.copy_metadata import read_copy_metadata
from openaudiocopy.application.writing.copy_storage import (
    CopyImage,
    discard_copy,
    load_copy,
)
from openaudiocopy.application.writing.copying import (
    DiscCopyService,
    unchecked_prefix_notice,
)
from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.layout.edges import MIN_CD_LBA
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFrameOffset,
    SampleFramePosition,
    SectorAddress,
)
from openaudiocopy.core.planning.plan import ExtractionSettings
from openaudiocopy.core.writing.copying import (
    starting_at_sector_zero,
    validate_copy_layout,
)
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.core.writing.model import plan_disc
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.virtual import MemoryPcm, PcmSource, VirtualDrive
from openaudiocopy.outputs.logfile import read_report


def test_copy_discovers_and_retains_extended_hidden_audio(tmp_path: Path) -> None:
    token = CancellationToken()
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.HTOA_NEGATIVE
    )
    backend = workspace.writer
    writer = WritingService(backend, tmp_path / "writes", backend.load, backend.reserve)
    service = DiscCopyService(writer, tmp_path / "copies")
    image = service.prepare(
        workspace.drive,
        ExtractionSettings(use_accuraterip=False),
        token,
        lambda _: None,
        lambda _: None,
    )
    assert sum(part.frames for part in image.opened.project.prefix) == 150 * 588
    with wave.open(str(image.image), "rb") as audio:
        assert audio.getnframes() == (workspace.drive.layout.lead_out + 150) * 588
        assert any(audio.readframes(150 * 588))
    assert any("before sector zero" in notice for notice in image.warnings)
    # An unsupported recorder refuses before writing, rather than dropping it.
    result = service.write(image, backend.media, WriteOptions(), token, lambda _: None)
    assert not result.written and "before sector zero" in result.error
    assert backend.media.blank and image.image.exists()


def source_disc(root: Path) -> VirtualWriter:
    token = CancellationToken()
    root.mkdir()
    first, second = root / "first.wav", root / "second.wav"
    wave_file(first, 375 * 588, value=1234)
    wave_file(second, 325 * 588, value=4321)
    opened = open_files((first, second), token)
    tracks = (
        replace(
            opened.project.tracks[0],
            index_one=75 * 588,
            indices=(200 * 588,),
            pre_emphasis=True,
        ),
        replace(opened.project.tracks[1], index_one=25 * 588, copy_permitted=True),
    )
    opened = replace(opened, project=replace(opened.project, tracks=tracks))
    writer = VirtualWriter(root / "recorder", identifier="virtual:source")
    service = WritingService(writer, root / "writes", writer.load, writer.reserve)
    result = service.write(opened, writer.media, WriteOptions(), token, lambda _: None)
    assert result.written and result.verification_status == "Matched"
    return writer


@pytest.mark.parametrize("same_drive", [False, True])
def test_complete_copy_preserves_pcm_gaps_indices_and_flags(
    tmp_path: Path, same_drive: bool
) -> None:
    token = CancellationToken()
    source = source_disc(tmp_path / "source")
    expected = source.recorded_bytes()
    expected_layout = source.load(source.recorder.identifier, token).layout
    destination = source if same_drive else VirtualWriter(tmp_path / "destination")
    writer = WritingService(
        destination, tmp_path / "writes", destination.load, destination.reserve
    )
    service = DiscCopyService(writer, tmp_path / "copies")
    copied = service.prepare(
        source.load(source.recorder.identifier, token),
        ExtractionSettings(),
        token,
        lambda _: None,
        lambda _: None,
    )
    assert load_copy(copied.receipt, token) == copied
    planned = plan_disc(copied.opened.project)
    assert planned.lead_out == expected_layout.lead_out
    assert tuple(t.index_one for t in planned.tracks) == (75, 400)
    assert planned.tracks[0].indices == (200,)
    assert planned.tracks[0].metadata.pre_emphasis
    assert planned.tracks[1].metadata.copy_permitted

    if same_drive:
        source.insert(CONDITIONS[0], token)
    result = service.write(
        copied, destination.media, WriteOptions(), token, lambda _: None
    )
    assert result.written and result.verification_status == "Matched", result.error
    assert destination.recorded_bytes() == expected
    assert copied.image.exists()
    discard_copy(copied, token)
    assert not copied.image.exists() and not copied.receipt.exists()


def test_failed_burn_can_retry_retained_copy_after_restart(tmp_path: Path) -> None:
    token = CancellationToken()
    source = source_disc(tmp_path / "source")
    destination = VirtualWriter(tmp_path / "destination")
    writer = WritingService(
        destination, tmp_path / "writes", destination.load, destination.reserve
    )
    service = DiscCopyService(writer, tmp_path / "copies")
    copied = service.prepare(
        source.load(source.recorder.identifier, token),
        ExtractionSettings(),
        token,
        lambda _: None,
        lambda _: None,
    )
    destination.insert(CONDITIONS[2], token)
    result = service.write(
        copied, destination.media, WriteOptions(), token, lambda _: None
    )
    assert not result.written
    assert copied.image.exists()
    source.insert(CONDITIONS[0], token)
    restored = load_copy(copied.receipt, token)
    destination.insert(CONDITIONS[0], token)
    result = service.write(
        restored, destination.media, WriteOptions(), token, lambda _: None
    )
    assert result.written and result.verification_status == "Matched"


def test_changed_copy_is_neither_burned_nor_discarded(tmp_path: Path) -> None:
    token = CancellationToken()
    source = source_disc(tmp_path / "source")
    writer = WritingService(source, tmp_path / "writes", source.load, source.reserve)
    service = DiscCopyService(writer, tmp_path / "copies")
    copied = service.prepare(
        source.load(source.recorder.identifier, token),
        ExtractionSettings(),
        token,
        lambda _: None,
        lambda _: None,
    )
    with copied.image.open("r+b") as stream:
        stream.seek(-4, 2)
        stream.write(bytes(4))
    source.insert(CONDITIONS[0], token)
    with pytest.raises(ValueError, match="changed"):
        service.write(copied, source.media, WriteOptions(), token, lambda _: None)
    with pytest.raises(ValueError, match="changed"):
        discard_copy(copied, token)
    assert copied.image.exists() and copied.receipt.exists()
    assert source.media.blank


def test_cancelled_source_does_not_create_a_writable_copy(tmp_path: Path) -> None:
    token = CancellationToken()
    source = source_disc(tmp_path / "source")
    writer = WritingService(source, tmp_path / "writes", source.load, source.reserve)
    service = DiscCopyService(writer, tmp_path / "copies")

    def progress(event: JobProgress) -> None:
        if event.phase == JobPhase.READING:
            token.cancel()

    with pytest.raises(JobCancelled):
        service.prepare(
            source.load(source.recorder.identifier, token),
            ExtractionSettings(),
            token,
            progress,
            lambda _: None,
        )
    assert not tuple(service.root.rglob("copy.json"))
    assert not tuple(service.root.rglob("*.wav"))
    assert not tuple(service.root.rglob(".oac-extraction*"))


@pytest.mark.parametrize(
    ("scenario", "problem"),
    [
        (Scenario.CLEAN, None),
        (Scenario.DENSE_ERRORS, "Track 01: 64 suspicious positions, the first at"),
        (Scenario.UNREADABLE, "read error"),
    ],
)
def test_problems_of_the_source_read_are_kept_with_the_copy_image(
    tmp_path: Path, scenario: Scenario, problem: str | None
) -> None:
    token = CancellationToken()
    workspace = open_workspace(tmp_path / "workspace", album_by_key("quick"), scenario)
    backend = workspace.writer
    writer = WritingService(backend, tmp_path / "writes", backend.load, backend.reserve)
    service = DiscCopyService(writer, tmp_path / "copies")
    assert workspace.drive.secure_settings is not None

    image = service.prepare(
        workspace.drive,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=workspace.drive.secure_settings,
            use_accuraterip=False,
        ),
        token,
        lambda _: None,
        lambda _: None,
    )

    if problem is None:
        assert image.read_problems == ()
    else:
        assert any(problem in line for line in image.read_problems)
    # A saved image is asked about again after a restart.
    assert load_copy(image.receipt, token).read_problems == image.read_problems

    if problem is not None:
        with pytest.raises(ValueError, match="not read cleanly"):
            service.write(image, backend.media, WriteOptions(), token, lambda _: None)
        assert not tuple((tmp_path / "writes").glob("write-*.json"))

    result = service.write(
        image,
        backend.media,
        WriteOptions(),
        token,
        lambda _: None,
        accept_read_problems=True,
    )

    assert result.written and result.report is not None, result.error
    report = json.loads(result.report.read_text())
    assert report["copy_source"] == {
        "read_problems": list(image.read_problems),
        "warnings": list(image.warnings),
        "read_problems_accepted": problem is not None,
    }


def copy_service(tmp_path: Path) -> tuple[DiscCopyService, VirtualWriter]:
    recorder = VirtualWriter(tmp_path / "recorder")
    writer = WritingService(
        recorder, tmp_path / "writes", recorder.load, recorder.reserve
    )
    return DiscCopyService(writer, tmp_path / "copies"), recorder


def sector_zero_source(
    root: Path, scenario: Scenario
) -> tuple[HardwareDrive, PcmSource]:
    """Load the virtual album whose first track starts at sector zero."""
    workspace = open_workspace(root / "workspace", album_by_key("zero"), scenario)
    return workspace.drive, workspace.backend.source


def authored_pcm(source: PcmSource, layout: DiscLayout, start: int = 0) -> bytes:
    """The disc's audio from a sector to the lead-out."""
    frames = SampleFrameCount((layout.lead_out - start) * 588)
    return source.read(SampleFramePosition(start * 588), frames)


def image_pcm(image: CopyImage) -> bytes:
    with wave.open(str(image.image), "rb") as audio:
        return audio.readframes(audio.getnframes())


def test_first_track_at_sector_zero_is_copied_without_positions_before_it(
    tmp_path: Path,
) -> None:
    token = CancellationToken()
    drive, source = sector_zero_source(tmp_path, Scenario.TRACKS_ONLY)
    assert drive.layout.tracks[0].start == 0
    service, recorder = copy_service(tmp_path)

    image = service.prepare(
        drive,
        ExtractionSettings(use_accuraterip=False),
        token,
        lambda _: None,
        lambda _: None,
    )

    expected = authored_pcm(source, drive.layout)
    assert image_pcm(image) == expected
    assert image.read_problems == ()
    assert any("the copy starts at sector zero" in line for line in image.warnings)
    assert not image.opened.project.prefix
    assert plan_disc(image.opened.project).tracks[0].index_one == 0

    result = service.write(image, recorder.media, WriteOptions(), token, lambda _: None)
    assert result.written and result.verification_status == "Matched", result.error
    # The recorder supplies the silent prefix before sector zero.
    assert recorder.recorded_bytes() == bytes(150 * 2352) + expected


def test_unread_prefix_is_settled_only_for_a_first_track_at_sector_zero() -> None:
    at_zero = DiscLayout(
        "at-zero",
        (
            DiscTrack(
                number=1,
                start=SectorAddress(0),
                end=SectorAddress(400),
                pregap_known=False,
            ),
        ),
        SectorAddress(400),
    )
    later = DiscLayout(
        "later",
        (
            DiscTrack(
                number=1,
                start=SectorAddress(33),
                end=SectorAddress(400),
                pregap_known=False,
            ),
        ),
        SectorAddress(400),
    )

    settled = starting_at_sector_zero(at_zero)
    assert settled.tracks[0].pregap_known
    assert settled.tracks[0].pregap_start == 0
    assert not settled.tracks[0].gap_assumed
    validate_copy_layout(settled)

    # A gap inside the program area still has to be measured.
    assert starting_at_sector_zero(later) == later
    with pytest.raises(ValueError, match="Track 01 gaps and indices are incomplete"):
        validate_copy_layout(later)


@pytest.mark.parametrize(
    ("scenario", "read_mode", "end"),
    [
        (Scenario.LEAD_IN_UNREADABLE, ReadMode.SEQUENTIAL, "first"),
        (Scenario.LEAD_OUT_UNREADABLE, ReadMode.SEQUENTIAL, "last"),
        (Scenario.LEAD_OUT_UNREADABLE, ReadMode.SECURE, "last"),
    ],
)
def test_samples_the_read_offset_puts_out_of_reach_are_copied_as_silence(
    tmp_path: Path,
    scenario: Scenario,
    read_mode: ReadMode,
    end: str,
) -> None:
    token = CancellationToken()
    drive, source = sector_zero_source(tmp_path, scenario)
    service, recorder = copy_service(tmp_path)

    image = service.prepare(
        drive,
        ExtractionSettings(
            read_offset_frames=SampleFrameOffset(scenario.read_correction),
            read_mode=read_mode,
            use_accuraterip=False,
        ),
        token,
        lambda _: None,
        lambda _: None,
    )

    # The authored disc has audio at both ends, so the silence is the fill.
    authored = authored_pcm(source, drive.layout)
    silence = bytes(47 * 4)
    if end == "first":
        assert any(authored[: 47 * 4])
        expected = silence + authored[47 * 4 :]
    else:
        assert any(authored[-47 * 4 :])
        expected = authored[: -47 * 4] + silence
    assert image_pcm(image) == expected

    notice = (
        f"The {end} 47 samples of the disc cannot be read at this drive's read "
        "offset. The copy has silence in their place."
    )
    assert notice in image.warnings
    assert image.read_problems == ()
    assert notice in load_copy(image.receipt, token).warnings
    report = read_report(next(image.receipt.parent.glob("*.log")))
    assert "Fill up missing offset samples with silence : Yes" in report

    result = service.write(image, recorder.media, WriteOptions(), token, lambda _: None)
    assert result.written and result.verification_status == "Matched", result.error
    assert recorder.recorded_bytes() == bytes(150 * 2352) + expected


def test_a_readable_disc_edge_is_copied_without_silence(tmp_path: Path) -> None:
    token = CancellationToken()
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.LEAD_OUT
    )
    service, _ = copy_service(tmp_path)

    image = service.prepare(
        workspace.drive,
        ExtractionSettings(
            read_offset_frames=SampleFrameOffset(47),
            overread=True,
            use_accuraterip=False,
        ),
        token,
        lambda _: None,
        lambda _: None,
    )

    # The drive also reads the first pregap, so the copy begins at sector -150.
    expected = authored_pcm(
        workspace.backend.source, workspace.drive.layout, MIN_CD_LBA
    )
    assert any(expected[-47 * 4 :])
    assert image_pcm(image) == expected
    assert not any("silence" in line for line in image.warnings)


def test_failed_read_keeps_only_its_extraction_report(tmp_path: Path) -> None:
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.UNREADABLE
    )
    service, _ = copy_service(tmp_path)

    with pytest.raises(ValueError, match="The extraction log is in"):
        service.prepare(
            workspace.drive,
            ExtractionSettings(use_accuraterip=False),
            CancellationToken(),
            lambda _: None,
            lambda _: None,
        )

    (folder,) = service.root.iterdir()
    left = tuple(folder.iterdir())
    assert left and all(path.is_file() for path in left)
    assert {path.suffix for path in left} == {".log", ".json"}
    assert not (folder / "copy.json").exists()


def test_image_without_a_saved_record_is_not_left_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.CLEAN
    )
    service, _ = copy_service(tmp_path)

    def storage_full(image: CopyImage, cancel: CancellationToken) -> None:
        assert image.image.exists()
        raise OSError("No space left for the copy record")

    monkeypatch.setattr(
        "openaudiocopy.application.writing.copying.save_copy", storage_full
    )
    with pytest.raises(OSError, match="No space left"):
        service.prepare(
            workspace.drive,
            ExtractionSettings(use_accuraterip=False),
            CancellationToken(),
            lambda _: None,
            lambda _: None,
        )

    left = tuple(path for path in service.root.rglob("*") if path.is_file())
    assert left and {path.suffix for path in left} == {".log", ".json"}


def test_undetermined_gap_is_refused_with_the_reason_gap_detection_gave(
    tmp_path: Path,
) -> None:
    layout = DiscLayout(
        "undeclared-gap",
        (
            DiscTrack(number=1, start=SectorAddress(0), end=SectorAddress(400)),
            DiscTrack(
                number=2,
                start=SectorAddress(400),
                end=SectorAddress(800),
                pregap_known=False,
            ),
        ),
        SectorAddress(800),
    )
    drive = VirtualDrive(layout, MemoryPcm(bytes(800 * 2352)))
    service, _ = copy_service(tmp_path)

    with pytest.raises(
        ValueError,
        match="Track 02 gaps and indices are incomplete: The virtual source does not",
    ):
        service.prepare(
            drive,
            ExtractionSettings(use_accuraterip=False),
            CancellationToken(),
            lambda _: None,
            lambda _: None,
        )
    assert not service.root.exists()


def test_every_open_track_is_named_with_its_own_reason() -> None:
    layout = DiscLayout(
        "open-gaps",
        (
            DiscTrack(number=1, start=SectorAddress(0), end=SectorAddress(400)),
            DiscTrack(
                number=2,
                start=SectorAddress(400),
                end=SectorAddress(800),
                pregap_known=False,
            ),
            DiscTrack(
                number=3,
                start=SectorAddress(800),
                end=SectorAddress(1200),
                indices_complete=False,
            ),
        ),
        SectorAddress(1200),
    )

    with pytest.raises(ValueError) as refusal:
        validate_copy_layout(layout, {2: "No position frames at its boundary"})

    assert str(refusal.value).splitlines() == [
        "Track 02 gaps and indices are incomplete: No position frames at its boundary",
        "Track 03 gaps and indices are incomplete",
    ]


@pytest.mark.parametrize(
    ("scenario", "summary", "warning"),
    [
        (
            Scenario.CLEAN,
            ("CD-Text: Read.", "Disc catalog number: Read.", "Track ISRCs: 6 read."),
            None,
        ),
        (
            Scenario.NO_DISC_METADATA,
            (
                "CD-Text: Not present.",
                "Disc catalog number: Not present.",
                "Track ISRCs: 6 not present.",
            ),
            None,
        ),
        (
            Scenario.INVALID_CD_TEXT,
            ("Disc catalog number: Read.", "Track ISRCs: 6 read."),
            "CD-Text: Could not read valid information.",
        ),
        (
            Scenario.METADATA_UNSUPPORTED,
            (),
            "Disc metadata could not be read; no text or codes will be written.",
        ),
    ],
)
def test_disc_metadata_statuses_are_information_unless_a_read_failed(
    tmp_path: Path,
    scenario: Scenario,
    summary: tuple[str, ...],
    warning: str | None,
) -> None:
    workspace = open_workspace(tmp_path, album_by_key("quick"), scenario)

    metadata = read_copy_metadata(workspace.drive, CancellationToken())

    assert metadata.summary == summary
    if warning is None:
        assert metadata.warnings == ()
    else:
        assert warning in metadata.warnings
        assert not set(metadata.summary) & set(metadata.warnings)


def test_a_gap_that_cannot_be_read_does_not_stop_the_copy(tmp_path: Path) -> None:
    token = CancellationToken()
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.GAP_NO_POSITION
    )
    backend = workspace.writer
    writer = WritingService(backend, tmp_path / "writes", backend.load, backend.reserve)
    service = DiscCopyService(writer, tmp_path / "copies")

    image = service.prepare(
        workspace.drive,
        ExtractionSettings(use_accuraterip=False),
        token,
        lambda _: None,
        lambda _: None,
    )

    # As in extraction, the track is written without the gap, and the user is
    # asked before the copy is burnt.
    assumed = [line for line in image.read_problems if "gap could not be read" in line]
    assert assumed
    assert all(line.endswith("is written as none") for line in assumed)


def test_the_notice_counts_only_the_sectors_left_unchecked() -> None:
    layout = album_by_key("quick").layout
    first = replace(
        layout.tracks[0],
        indices=(
            TrackIndex(0, SectorAddress(-147)),
            *(index for index in layout.tracks[0].indices if index.number != 0),
        ),
    )
    partial = replace(layout, tracks=(first, *layout.tracks[1:]))

    assert unchecked_prefix_notice(partial, "Sector -148: SCSI sense 04/3e/02") == (
        "The first 3 sectors of the disc could not be checked for hidden audio. "
        "Sector -148: SCSI sense 04/3e/02."
    )


def test_a_partly_readable_first_pregap_is_copied_from_where_it_was_read(
    tmp_path: Path,
) -> None:
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.PARTIAL_PREGAP
    )
    service, _ = copy_service(tmp_path)

    image = service.prepare(
        workspace.drive,
        ExtractionSettings(use_accuraterip=False),
        CancellationToken(),
        lambda _: None,
        lambda _: None,
    )

    expected = authored_pcm(workspace.backend.source, workspace.drive.layout, -100)
    assert image_pcm(image) == expected
    assert image.read_problems == ()
    assert (
        "The first 50 sectors of the disc could not be checked for hidden audio. "
        "The drive cannot read before sector -100."
    ) in image.warnings
