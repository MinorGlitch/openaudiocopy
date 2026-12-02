"""A repair outcome is appended once to each log file of the extraction."""

from pathlib import Path

from support.ctdb_repair import setup_repair

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.outputs.logfile import REPORT_SEPARATOR, read_report


def test_repair_is_appended_once_to_each_log_file(tmp_path: Path) -> None:
    # The FLAC and MP3 reports share the album log; the third preset has its
    # own log in its own folder.
    encodings = (
        OutputPreset(),
        OutputPreset(identifier="mp3", name="MP3", settings=Mp3Settings()),
        OutputPreset(identifier="copy", folder="Copy"),
    )
    proposal = setup_repair(tmp_path, encodings=encodings)
    original = proposal.context.original
    assert original.log_path is not None
    album_log, mp3_log, copy_log = (
        original.log_path,
        *(log.path for log in original.preset_logs),
    )
    assert mp3_log == album_log and copy_log != album_log

    apply_repair(proposal, CancellationToken())

    separator = REPORT_SEPARATOR.replace("\r\n", "\n")
    album_reports = read_report(album_log).split(separator)
    copy_reports = read_report(copy_log).split(separator)
    assert len(album_reports) == 3 and len(copy_reports) == 2
    for reports in (album_reports, copy_reports):
        assert "No new Test or Copy pass was performed." in reports[-1]
        assert not any(
            "No new Test or Copy pass was performed." in report
            for report in reports[:-1]
        )
