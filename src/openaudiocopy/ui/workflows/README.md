# Workflow views

These Qt views call the application services. Long operations run on workers;
configuration, progress and results are separate parts of each task. See the
[current UI reference](../../../../docs/ui/REFERENCE.md) for the EAC resources
and deliberate OpenAudioCopy additions.

## Extraction and discs

`EngineExtractionDialog` is the active Test/Copy progress view. It receives actual
engine progress and measured results. `EngineResultsDialog` presents the status
report, log export and secondary recovery actions. Original read results remain
unchanged when a later repair succeeds. See [Testing flow](../../../../docs/extraction/TEST_FLOW.md).

`LayoutDiscoveryDialog` is the compact Detect Gaps window (EAC's Analyzing) used by F4 and automatic
layout discovery. It closes after the worker finishes; the controller checks
whether the requested operation's boundaries are now known before continuing.
`CopyRangeDialog` selects a half-open audio interval from the supplied layout.
Gap analysis and hidden-audio operations use their own bounded services.

The error-correction grid reflects actual rereading events and the selected
16/32/64-attempt budget, or the OpenAudioCopy Extended limit of 128. It does not
fabricate activity to resemble the original
application's different retry schedule.

`ui/writing` owns the CD Layout Editor, write options, progress, copying and
writer-offset calibration views. Virtual media controls use the same recorder
services as physical operations.

## File tools

Comparison, conversion, CUE splitting, verification, tagging, ReplayGain and audio
editing work with saved files. Disc removal must not close them. Document windows
remain tracked by the main window so shutdown can stop their workers and settle
publication safely.

`VerifyRipsDialog` runs saved-file verification and reviewed CTDB repair through
`application/rips`. It keeps its queue independent of the inserted CD. The
compression queue presents persisted encoder tasks; pause, resume and discard
invoke the real queue and its ownership checks.

## Metadata and settings

Metadata lookup uses the provider chosen in the main toolbar, starts automatically
and separates release selection from field/artwork review. Applying accepted
metadata updates the current disc's library record. Library maintenance, import
review and tag editing keep their existing replacement/conflict rules.

Submit CD Information checks the information and asks before `SubmissionDialog`
sends it to GNUDB on a worker; MusicBrainz opens its attach page instead. See
[Submit CD Information](../../../../docs/metadata/METADATA.md#submit-cd-information).

`CDInformationDialog` stages a frozen `CDInformation` result. Callers commit it
only after acceptance. Cancel does not modify the source. Offset configuration
likewise stages a correction for the selected drive identity.

AccurateRip takes results only from EAC and dBpoweramp, so its submission
window keeps EAC's layout, sends nothing and says why. This does not affect
AccurateRip verification or published drive-offset lookup. `ctdb_submission.py`
shows a CTDB submission's fields before sending when the user asks for that.

## Historical presentation previews

`ExtractionDialog`, `AnalyzingDialog`, `ResultsDialog`,
`AccurateRipResultsDialog` and `PossibleErrorsDialog` remain isolated previews
from the initial UI milestone. Their timers and sample results are not used for
production extraction or analysis. Preview logs explicitly identify themselves.
Do not use those classes as the integration point for new engine behavior.
