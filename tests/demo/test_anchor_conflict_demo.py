"""The virtual workspace withdraws a wrong overlap without publishing a Copy."""

from pathlib import Path

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, PassStatus
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.saved_audio import SavedAudioStore


def test_wrong_anchor_demo_fails_test_and_keeps_originals_without_copy(
    tmp_path: Path,
) -> None:
    workspace = open_workspace(
        tmp_path / "virtual", album_by_key("quick"), Scenario.WRONG_ANCHOR
    )
    workspace.backend.fast = True
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    drive = workspace.drive.with_layout(layout)
    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        layout,
        [1],
        {},
        output,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(
                quality=RecoveryQuality.LOW,
                align_reads=False,
                use_c2=False,
            ),
            use_accuraterip=False,
            use_ctdb=False,
        ),
        operation=ExtractionOperation.TEST_COPY,
    )
    tasks = ExtractionTasks(tmp_path / "virtual" / "jobs")
    try:
        result = tasks.start(plan, drive, token, lambda _: None, mode=FetchMode.OFFLINE)
        assert result.phase == JobPhase.FAILED
        assert not result.outputs
        assert len(result.tracks[0].passes) == 1
        reading = result.tracks[0].passes[0]
        assert reading.kind == ReadPass.TEST and reading.status == PassStatus.FAILED
        assert reading.recovery.conflicting_order_ranges
        saved = result.saved_audio
        assert saved is not None
        reader = SavedAudioStore(saved).reading(ReadPass.TEST, 1)
        challenged = []
        sources = sorted(
            (
                attempt.source
                for attempt in saved.attempts
                if attempt.kind == ReadPass.TEST and attempt.track == 1
            ),
            key=lambda source: source.start,
        )
        for source in sources:
            attempt = reader.previous(source, layout.media_id, token)
            assert attempt is not None and attempt.observations
            if any(
                source.start < conflict.end and conflict.start < source.end
                for conflict in reading.recovery.conflicting_order_ranges
            ):
                challenged.append(attempt)
        assert challenged and all(len(item.observations) >= 6 for item in challenged)

        # Reported holes can span several retained attempts. Every frame in each
        # hole must still have its original observations available for recovery.
        for unresolved in reading.recovery.unresolved_ranges:
            position = unresolved.start
            for source in sources:
                if source.end <= position or source.start >= unresolved.end:
                    continue
                assert source.start <= position
                position = max(position, source.end)
            assert position >= unresolved.end
    finally:
        tasks.close()
