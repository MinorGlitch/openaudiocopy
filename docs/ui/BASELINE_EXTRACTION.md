# Extraction and disc-utility UI baseline

This pass compares controls and command flow with EAC 1.8's dialogs. EAC's
dialog layouts set the arrangement. OAC does not match their runtime appearance
pixel for pixel on macOS, Linux or Windows. Native fonts, button ordering and
scaling stay platform dependent.

## Coverage

| Screen | EAC reference | Current baseline and change |
| --- | --- | --- |
| Track extraction / Test & Copy / Test | Extraction progress dialog | Already corrected: starts automatically, Track and Total Progress, elapsed time/speed/remaining, Status, Skip Track and Cancel. No network or fixture controls. **Error correction :** and its indicator show in every read mode, as in EAC. The window closes when the run ends, and the status report follows. The window does not stay behind the report with OK. |
| Range / image extraction | Range extraction progress dialog | Already uses the single Progress group and Cancel. Actual reading measurements supply the timing and error-correction use. Unchanged. |
| Status and Error Messages | Status and Error Messages dialog | Restored **Track status and errors** (**Range status and errors** for a range) and **Create Log**. The report occupies the main area. The buttons follow EAC's order: **Possible Errors**, **Create Log**, then **OK** on the right. OAC's CTDB repair expands from **Repair options** and is collapsed by default. |
| Detect Gaps | Gap detection progress dialog | Already corrected: **Detect Gaps** (EAC's **Analyzing**), **Detecting Pre-Track Gaps**, current track and Cancel. Discovery runs on the existing worker. Unchanged. |
| Copy Range | Copy Range dialog | Separate start/end sections with sliders, block positions, track and relative time, and Snap Gap / Snap Track. Playback has EAC's scan toggles, and the play position's track and relative time and the total duration/space appear below. Each end stays 50 sectors from the other. Editable minute/second/frame controls and Pause are portable additions. |
| Test Gaps On Silence | Test Gaps On Silence dialog | Gap before track, Length, Silence and Peak Level keep the original result columns. Inconclusive results and audition are explicit OAC additions. Unknown coverage is never displayed as silence. Unchanged. |
| Hidden-audio discovery / analysis | No equivalent EAC window | OAC extension. Uses ordinary discovery, sample-coverage reporting, audition and Copy actions. Does not claim that unreadable first-track audio is absent. Unchanged. |
| Pre-emphasis review | No equivalent EAC window | OAC extension. Keeps track indications, conflicting observations and user choices separate. Unchanged. |
| CTDB repair | OAC repair extends EAC's report/plugin flow | Secondary report controls keep the existing workers, cancellation, confirmation, retained audio and original read results. Expands while a repair runs and cannot collapse until the worker settles. |
| Verify Saved Rips | OAC extension | Now an independent nonmodal window. Reopening the command brings forward the existing window for the current real/virtual workspace. Disc changes do not dismiss file work. |
| ReplayGain | OAC extension | Now an independent nonmodal window. Scan/review/tag controls and worker cancellation stay intact. Disc changes do not dismiss it. |
| Saved Extractions | OAC extension for finishing encoding and publication | Task selection with Resume, View results and Discard working files. Resume appears only when encoding, publication or cleanup is unfinished. Reading is never resumed, as in EAC. |

**Possible Errors → Glitch Removal** opens the selected track or suspicious
region in an editable working copy and starts the existing glitch-repair
preview at sensitivity 1024 for both channels. Apply, Discard and Undo use the
ordinary editor. Saving requires a separate filename and rejects aliases of the
original. The extracted audio and its Test/Copy log stay unchanged. **Inspect
audio** remains a separate read-only choice. The ordinary file reader also
supports compressed outputs. EAC offers this action only for WAV files.

In EAC, this action repairs the interval in the saved WAV behind a progress
window. EAC writes directly to the WAV, and the changes remain after
cancellation. OAC's copy and preview are a deliberate preservation improvement.
OAC's repair uses its own glitch-repair algorithm. This UI work does not claim
sample-for-sample agreement with EAC's repaired output.

The audition and its editor remain owned modal children so that shared playback
and temporary result audio last as long as they are in use. The independently
opened Process Audio window remains nonmodal.

## Related documents

Existing behavior decisions remain in [TEST_FLOW.md](../extraction/TEST_FLOW.md)
and [GAP_SILENCE.md](../extraction/GAP_SILENCE.md).

## Validation

Qt workflow coverage runs the production menu paths, report expansion, repair
completion, retained-audio cleanup, cancelled handoffs, independent file
windows, duplicate saved-rip activation, disc-removal handling and shutdown.
The virtual-disc Test, F4 and Copy Range renderers were rerun. Result
screenshots cover both collapsed and expanded repair controls, inspected at
native widget sizes. This UI pass changed no reading, verification, repair or
audio-acceptance algorithm.
