"""Report projections preserve pass results without repeating the plan."""

import json
from dataclasses import asdict
from pathlib import Path

from core.test_selected_extraction import indexed_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.outputs.manifest import manifest_document


def test_virtual_test_copy_manifest_preserves_pass_results(
    tmp_path: Path,
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
        private_report_paths=False,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED
    assert result.details is not None
    original = asdict(result)
    serialized = json.loads(json.dumps(original, default=str))

    document = manifest_document(plan, result)
    saved = document["result"]
    assert isinstance(saved, dict)
    assert saved["details"]["settings"]["read_sectors"] == plan.settings.read_sectors
    for actual, expected in zip(saved["tracks"], serialized["tracks"], strict=True):
        assert actual["comparison"] == expected["comparison"]
        for reading, original_pass in zip(
            actual["passes"], expected["passes"], strict=True
        ):
            assert reading["digest"] == original_pass["digest"]
            restored = []
            for group in reading["checksums"]:
                for value in group["values"]:
                    restored.append(
                        {
                            **{
                                key: item
                                for key, item in group.items()
                                if key not in ("values", "zero_samples", "pcm_format")
                            },
                            "definition": {
                                "algorithm": value["algorithm"],
                                "zero_samples": group["zero_samples"],
                                "pcm_format": group["pcm_format"],
                            },
                            "value": value["value"],
                        }
                    )
            assert restored == original_pass["checksums"]
            assert reading["independent"] == original_pass["independent"]
            assert (
                reading["accuraterip"]["status"]
                == original_pass["accuraterip"]["status"]
            )
    assert len(saved["ctdb"]) == len(serialized["ctdb"])
    assert (
        saved["file_passes"][0]["file"]["filename"]
        == result.file_passes[0].file.filename
    )
    saved_plan = document["plan"]
    assert isinstance(saved_plan, dict)
    assert "_total_work" not in saved_plan
    assert "_read_for_verification" not in saved_plan
    assert asdict(result) == original
