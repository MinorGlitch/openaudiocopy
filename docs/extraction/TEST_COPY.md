# Test & Copy and extraction logs

Test Selected Tracks, Test & Copy Selected Tracks, and Test & Copy Image run as
ordinary engine jobs. WAV and encoded outputs use the same copy pass. Test-only
jobs write a manifest and a log, and no PCM, WAV, encoded audio or CUE files.

[Testing flow](TEST_FLOW.md) describes the command and the progress window.

## Responsibilities

- `core/models/operation.py` selects Test, Copy or Test & Copy independently of
  output format. A frozen plan supplies identical ranges and settings to each pass.
- `core/jobs/reading.py` runs one track pass through the secure or sequential
  reader, sample correction, gap selection and checksum stream. Test passes
  write to a discard sink. Copy passes feed the spool and encoders.
- `core/jobs/runner.py` coordinates the passes and output publication. For each
  planned file, its test pass completes before its copy pass starts. For an
  image, every track in it is tested before the image's copy starts. One
  exclusive drive session covers the whole job, and the runner checks for
  cancellation between passes.
- `core/jobs/model.py` stores each pass's terminal state, digest, exact coverage,
  missing ranges, recovery results, AccurateRip result and elapsed duration.
  Track summaries are derived from these records, so no field is stored twice.
- `core/jobs/comparison.py` holds the agreement policy. The output codec plays
  no part in the Test/Copy comparison.
- `application/extraction_records.py` appends checksums to the native library
  through a result sink. The audio engine does not import SQLite or Qt.
- `outputs/report.py` and `report_pass.py` render the same immutable result for
  automatic logs and Save Log. Library and log failures stay visible.

## Agreement and read independence

Both CRC-32 and SHA-256 must agree, computed by identical definitions over
exactly the same source coverage. A disagreement gives Mismatch. Missing audio
or an interrupted pass gives Incomplete. If a pass was never attempted, the
comparison stays Not run. The read comparison never changes the outcome of
extraction or output publication. For example, the grid shows `Failed · Match`
when both reads agree but writing fails. A kept output can also carry a
mismatch warning, because OpenAudioCopy keeps the copy the user asked for
whether or not the reads agree. As in EAC, a Test/Copy mismatch does not make
the log say `There were errors`. Both CRCs are in the track's block, and the
log's OpenAudioCopy section and the manifest note the mismatch.

The secure reader requires independent acquisitions. Acquisition IDs are also
tracked across the whole session, over both passes and across track
boundaries. Sequential Test and Test & Copy ask for the adapter's cache bypass
where the adapter supports it. If the returned blocks do not show independent
acquisition, equal checksums are reported as a match with independence
unconfirmed. A second read command or a reopened session alone does not confirm
that the drive read the medium again.

Missing boundary samples keep their explicit intervals and make the native
checksum coverage incomplete. The library stores this completeness flag, so a
later comparison with history cannot treat padded audio as complete coverage.
AccurateRip still describes its own verification checksum window and can
succeed when audio is missing outside that window. Each pass keeps its own
result.

## Persistence and logs

The library appends completed checksum results and keeps any metadata or
artwork edited since the job was planned. An explicit edition identity takes
precedence over a unique TOC match. The library does not overwrite an
ambiguous edition. Test and Copy results are stored under separate purposes,
and a test run ID is the job ID plus `:test`. The current development schema is
version 1 and stores coverage completeness as a nullable value. A missing
completeness value stays unknown and cannot establish a match. The library
rejects earlier development schemas and leaves them unchanged; there is no
migration chain. Checksum history uses no EAC storage or export format.

The [extraction JSON format](../architecture/JSON_FORMATS.md#extraction) stores per-pass records
and self-contained settings and file mappings for each run. Checksums over the
same exact audio coverage share one coverage record. The manifest stores each
checksum and recovery state once, with no flattened copy. The human-readable log
follows EAC's section order and field names: drive and settings, TOC, track or
range results, AccurateRip results, extraction summary, then CTDB. Image jobs
use "Range status and errors" and "Selected range", with Test/Copy CRCs
accumulated over each entire image stream, including gaps and padding. Test-only
reads accumulate these values without spooling audio. Each image has its own
range record. Encoder variants share their source range's read CRCs. Per-track
checksums stay separate in the manifest and the AccurateRip summary. A complete
read CRC never implies that output publication succeeded. The log identifies
OpenAudioCopy as the writer. The manifest keeps detailed native measurements and
source locations. The log shows suspicious positions and output failures. Peak,
speed and secure read quality come from measured native facts; see
[log measurements](EXTRACTION_LOGS.md). The report uses UTF-16LE with a BOM and
CRLF. It does not claim that EAC produced or cryptographically signed the file.

Automatic logs are named as EAC names its log, `<artist> - <album>.log` for
tracks and the audio file's own name for an image or a range; see
[log name](EXTRACTION_LOGS.md#log-name).
Save Log exports the displayed report, including a completed repair section,
and offers Append, Replace or Cancel for an existing report. Appending keeps
the existing reports and inserts EAC's 60-hyphen separator. Both operations
write the file atomically, and Append refuses a file that changed since it was
inspected. When an automatic log write fails, the published audio stays, and the
job reports the failure and records it in the manifest when it can. Preflight
failures, which happen before the workspace exists, stay visible in the results
dialog and can be exported from there.

Logs record the extraction's final result. Later retries in the compression
queue keep their own attempt history in `encoding.json` and leave past
extraction results as they were. A CTDB repair the user starts appends its own
outcome and updates the current outputs, and the original read checksums keep
their labels. Restart recovery and physical-drive validation are separate work.

## Behavioral references

[CUERipper](https://github.com/gchudov/cuetools.net/blob/master/CUERipper/frmCUERipper.cs)
calls TestBeforeCopy before its output workflow. Its
[settings documentation](https://cue.tools/wiki/CUERipper_Settings) describes a
whole-disc test before extraction. OpenAudioCopy schedules Test and Copy per
file, which works for both track files and session images.
[Whipper's ReadVerifyTrackTask](https://github.com/whipper-team/whipper/blob/master/whipper/program/cdparanoia.py)
records distinct test and copy checksums and compares them separately from
encoding. [EAC's FAQ](https://exactaudiocopy.org/faq/) describes the Test/Copy
CRC comparison as agreement between reads. These projects were consulted for
their behavior only. OpenAudioCopy copies no code from them.

## Validation

Deterministic cases cover both reading modes, multiple buffer sizes, gap policies,
track and image output, cache replay and bypass, corruption, missing boundaries,
media change, cancellation, initialization errors and output and log failure.
Both passes also run against the frozen AccurateRip fixtures. Qt tests cover
every connected command, native history, metadata preservation, CRC columns,
failed output with matching reads and identical saved logs.

When the Test & Copy milestone was completed, 1,450 tests passed on macOS and
in the Linux container. Ruff, Pyrefly and the installed-package smoke test
passed. Two independent verifier agents reviewed the reading and comparison
path and the UI, persistence and log integration. Their extra probes found no
remaining defects. That milestone did not validate Windows runtime or physical
CD behavior.

Range-report regressions cover whole-image CRCs across read buffer sizes,
test-only reads, FLAC output, multiple sessions, interrupted reads and failed
publication. Cancelling a later image keeps the completed image's result. The
cancelled image's aborted range keeps its intended filename, and its status
shows that publication failed. These checks pass on macOS and Linux.
