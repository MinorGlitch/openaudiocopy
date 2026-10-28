# Workflow views

These Qt components present the application services. The active extraction
workflow is `EngineExtractionDialog`, backed
by the real audio engine. Its Test/Copy command, progress and completion contracts
are documented in [Testing flow](../../../../docs/TEST_FLOW.md). The older
`ExtractionDialog` below is an isolated presentation preview, not the active
extraction workflow.

## State and integration

`ExtractionDialog` takes track titles, begins queued, and exposes `start()`,
`advance()`, `phase`, `phase_changed(str)` and immutable `results`. Its QTimer is
only a deterministic UI demonstration. Skip, Cancel, Escape and completion stop
or advance that demonstration without reading audio or writing files.
`demo=False` cannot start extraction. Replace the preview driver with a typed
future-core adapter rather than making the timer pretend to process audio.

`ResultsDialog` accepts immutable `TrackResult` values. Preview reports clearly
state that no audio, checksum or AccurateRip work occurred. Create Log saves
only this explicitly marked presentation report. `AccurateRipResultsDialog`
and `PossibleErrorsDialog` present verification and suspicious positions;
these old preview dialogs retain disabled processing controls. Real engine results
use `AuditionDialog` for saved WAV/FLAC suspicious-position playback. Glitch removal
remains separate work. See [Playback](../../../../docs/PLAYBACK.md).

`CopyRangeDialog` returns a half-open pair of frame positions. Minutes, seconds,
frames, block edits and sliders stay synchronized; OK rejects empty or reversed
ranges. Snap Track currently chooses the nearest supplied track boundary. This uses the supplied disc layout. Snap Gap needs actual gap data and is disabled.
The time input row is a portable editing addition to the observed EAC layout.

`LayoutDiscoveryDialog` is the active **Analyzing** window for F4 and automatic
CUE/image discovery. It displays real track/index progress, closes when the
worker finishes, and leaves commit/continuation checks to the controller.
See [Disc layout discovery](../../../../docs/DISC_LAYOUT.md). The older
`AnalyzingDialog` is an isolated presentation preview, not the active workflow.

## Verification

`tests/test_workflows.py` covers preview completion, skip/cancel/late updates,
backend-unavailable mode, range synchronization/validation/clamping, snapping,
verification disclosure, log output and suspicious-position grouping. The
tests use Qt interactions and deterministic transitions, not a real drive.

`AccurateRipSubmissionDialog` permits local inspection of the reminder and
advanced proxy fields, but never submits or creates a computer identifier.
`AccurateRipConfigureDialog` displays supplied drive/offset information; it never
detects or configures a drive. `CDInformationDialog.information` returns a frozen
`CDInformation` value; callers must only commit it after Accepted. Cancel leaves
the source object untouched. The editable genre field uses the same 148 labels
as the main metadata form, checked against the original genre catalog.

## Extraction and queue refinements

The extraction view also uses these public screenshots as visual references:

- <https://free-audio-editors.ru/img/exact-audio-copy_04.webp>
- <https://img.stereo.ru/v3/images/c1/17dd538-24c3-4e6c-8394-37e8f7812354.png>

They show a current-position field to the right of the track progress bar, a
full-width total progress bar, and a compact dark-red error-correction matrix.
`ErrorCorrectionIndicator` uses Qt drawing driven by recovery events. Each row represents 16 acquisitions. The active view sizes
the grid to our configured 16/32/64-read budget (one/two/four rows); EAC's own
one/three/five-round policy is not substituted for the native recovery policy.
Only explicit rereading events light cells. Completed rounds retain a dim
history mark, while normal comparison reads stay inactive. The retry text keeps
its layout space when cleared. The older preview remains inactive. No original
bitmap, fabricated errors, or guessed retry state is used.

`ExtractionDialog` accepts optional `track_numbers`, `mode` and `output_format`
keywords. The selected subset keeps its original disc track numbers in the
heading, preview filenames and results. The mode only labels the requested UI
operation; it does not implement testing, copying, cataloging or encoding.

`CompressionQueueDialog` displays Filename and Path columns, Make all compression
tasks sleep, Delete Task(s), and OK. It opens empty by
default and can accept explicitly labeled `CompressionTask` preview entries.
Deletion confirms removal of presentation entries only. Sleep changes local
presentation state; neither operation starts a compressor or changes any file.
