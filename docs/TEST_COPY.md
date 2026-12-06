# Test & Copy and extraction logs

Test Selected Tracks, Test & Copy Selected Tracks, and Test & Copy Image now use
real engine jobs. Both WAV and encoded outputs use the same copy pass. Test-only
jobs write a manifest and log but no PCM, WAV, encoded audio or CUE files.

The command and progress-window behavior is documented in [Testing flow](TEST_FLOW.md).

## Responsibilities

- `core/models/operation.py` selects Test, Copy or Test & Copy independently of
  output format. A frozen plan supplies identical ranges and settings to each pass.
- `core/jobs/reading.py` runs one track pass through the existing secure or
  sequential reader, sample correction, gap selection and checksum stream.
  Test passes use a discard sink. Copy passes feed the existing spool and encoders.
- `core/jobs/runner.py` coordinates the passes and output publication. For each
  planned file, its test pass completes before its copy pass starts. An image
  tests all constituent tracks before creating that image's copy. One exclusive
  drive session covers the entire job; cancellation is checked between passes.
- `core/jobs/model.py` stores each pass's terminal state, digest, exact coverage,
  missing ranges, recovery results, AccurateRip result and elapsed duration.
  Track summaries are derived from these records rather than duplicated fields.
- `core/jobs/comparison.py` owns agreement policy. The output codec does not
  participate in test/copy comparison.
- `application/extraction_records.py` appends checksums to the native library
  through a result sink. The audio engine does not import SQLite or Qt.
- `outputs/report.py` and `report_pass.py` render the same immutable result for
  automatic logs and Save Log. Library and log failures remain visible.

## Agreement and read independence

Both CRC-32 and SHA-256 must agree under identical definitions and exact source
coverage. A disagreement produces Mismatch. Missing audio or an interrupted pass
produces Incomplete. If a pass was never attempted, comparison remains Not run.
Read comparison never changes the extraction or output-publication outcome.
For example, the grid displays `Failed · Match` if both reads agree but writing
fails. A retained output may also have a mismatch warning; agreement is not a
condition for preserving the copy the user requested. As in EAC, a Test/Copy
mismatch does not make the log say `There were errors`: both CRCs are in the
track's block, and the mismatch is noted in the log's OpenAudioCopy section and
the manifest.

The existing secure reader requires independent acquisitions. Acquisition IDs
are additionally tracked across the entire session, including both passes and
track boundaries. Sequential Test and Test & Copy request the adapter's cache
bypass when supported. If the returned blocks do not establish independent
acquisition, equal checksums are reported as matching with independence
unconfirmed. A second read command or a reopened session alone does not confirm
that the drive read the medium again.

Missing boundary samples retain their explicit intervals and make native
checksum coverage incomplete. This completeness flag survives library storage;
historical comparison cannot silently treat padded audio as complete coverage.
AccurateRip still describes its verification checksum window and can succeed even
when missing audio exists outside that window. Each pass retains its own result.

## Persistence and logs

The library appends completed checksum results without replacing metadata or
artwork edited since the job was planned. An explicit edition identity takes
precedence over a unique TOC match. Ambiguous editions are not overwritten.
Test and copy purposes remain distinct; test run IDs use the job ID plus `:test`.
The current development schema is version 1 and stores nullable coverage
completeness. Missing completeness stays unknown and cannot establish a match.
Earlier development schemas are rejected unchanged, without a migration chain.
No EAC storage or export representation is introduced.

The [extraction JSON format](JSON_FORMATS.md#extraction) stores per-pass records
and self-contained settings and file mappings for each run. Checksums over
the same exact audio coverage share one coverage record. There is no duplicated flattened
checksum or recovery state in the manifest. The human-readable log follows EAC's
section order and familiar fields: drive/settings, TOC, track or range results,
AccurateRip results, extraction summary, then CTDB. Image jobs use "Range status
and errors" and "Selected range", with Test/Copy CRCs accumulated over each entire
image stream, including gaps and padding. Test-only reads accumulate these values
without spooling audio. Multiple images have separate range records, while encoder
variants share their source range's read CRCs. Per-track checksums remain separate
in the manifest and AccurateRip summary. A complete read CRC never implies that
output publication succeeded. The log identifies OpenAudioCopy as the writer.
Detailed native measurements and source locations remain in the manifest; suspicious
positions and output failures remain visible in the log. Peak, speed and secure
read quality use measured native facts, described in [log measurements](EXTRACTION_LOGS.md).
The report uses UTF-16LE with a BOM and CRLF. It does not claim that EAC produced
or cryptographically signed the file.

Automatic logs are published as `OpenAudioCopy-<job-id>.log` in the job folder.
Save Log exports the displayed report, including a completed repair section,
and offers Append, Replace or Cancel for an existing report. Appending preserves
the existing reports and inserts EAC's 60-hyphen separator. Both operations publish
atomically; append rejects a file changed since it was inspected. A failed automatic log write
preserves published audio, reports the failure and records it in the manifest
when possible. Preflight failures before workspace creation remain visible in
the results dialog and can be exported there.

Logs capture the extraction's final result. Later compression-queue retries keep
their own attempt history in `encoding.json`; they do not rewrite past extraction
results. An explicit CTDB repair appends its own outcome and updates the current
outputs without relabelling the original read checksums. Restart recovery and
physical-drive validation remain separate work.

## Behavioral references

[CUERipper](https://github.com/gchudov/cuetools.net/blob/master/CUERipper/frmCUERipper.cs)
calls TestBeforeCopy before its output workflow. Its
[settings documentation](https://cue.tools/wiki/CUERipper_Settings) describes a
whole-disc test before extraction. OpenAudioCopy's per-file schedule is an
explicit choice compatible with both track files and session images.
[Whipper's ReadVerifyTrackTask](https://github.com/whipper-team/whipper/blob/master/whipper/program/cdparanoia.py)
records distinct test/copy checksums and compares them separately from encoding.
[EAC's FAQ](https://exactaudiocopy.org/faq/) describes Test/Copy CRC comparison as
agreement between reads. These are behavior references; upstream implementation
code is not copied into OpenAudioCopy.

## Validation

Deterministic cases cover both reading modes, multiple buffer sizes, gap policies,
track and image output, cache replay and bypass, corruption, missing boundaries,
media change, cancellation, initialization errors and output/log failure.
Both passes also run against the existing fixed AccurateRip fixtures.
Qt tests exercise every connected command, native history, metadata preservation,
CRC columns, failed output with matching reads and identical saved logs.

Original Test & Copy milestone validation: 1,450 tests passed on macOS and in the
Linux container. Ruff,
Pyrefly and the installed-package smoke test passed. Two independent verifier
agents reviewed the reading/comparison path and UI/persistence/log integration;
their additional probes found no remaining defects. Windows runtime and physical
CD behavior have not been validated by this milestone.

Range-report regressions cover whole-image CRCs across read buffer sizes, test-only
reads, FLAC output, multiple sessions, interrupted reads and failed publication.
Cancelling a later image preserves the completed image's result. Its aborted
range retains the intended filename, while its status makes failed publication
explicit. These checks pass on macOS and Linux.
