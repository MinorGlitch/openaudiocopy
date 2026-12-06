# Testing and extraction window

The Test Selected Tracks command starts the worker as soon as the progress window
opens. It does not ask for an audio destination or present a second Start button.
With no tracks checked, it selects all audio tracks. Test history and the native
log stay under the current library's `test-results` directory, including the
isolated virtual library. Test never creates audio files.

The track window has Test/Copy Track, track title or filename, Track Progress,
Total Progress, Status, Skip Track and Cancel. The range/image variant has one
Progress group and Cancel. Time, speed and estimates come from monotonic time and
actual job progress. Audio position uses minutes, seconds and hundredths derived
from CD sectors. File-writing work does not inflate the displayed CD reading speed.
The error-correction display shows the rereading rounds a block has used.
Verification results are reported separately.

Skip Track asks EAC's question, *Do you really want to skip this track?*, and
interrupts the current pass cooperatively. A request is bound to its track and
Test/Copy pass, so a question left open cannot skip a later track. As in EAC,
Test & Copy goes on to Copy after a skipped Test. Skipped PCM is discarded, no
checksum is recorded for the skipped pass, and incomplete CTDB results cannot
verify or repair that pass. No CUE sheet is published if it would reference a
skipped output. Images cannot skip individual tracks.

Cancel, Escape and closing the window ask *Do you really want to cancel
extraction?* first; No leaves the extraction running. When the application is
ended by the system (a terminate or interrupt signal) the extraction is
cancelled without asking. Cancel stops the entire job and waits for worker
cleanup.

When the run ends the progress window closes. As in EAC, the status report
(Status and Error Messages) then opens when General → Show status dialog after
extraction is enabled. Shutdown never opens a new result window. Test updates Test
CRC and preserves a previous Copy CRC; Copy preserves a previous Test CRC.

### Shut down, restart or hibernate when finished

With General → **On extraction offer the possibility to** ticked, the progress
window has a box to shut down, restart or hibernate the computer (the action
chosen there) when the extraction finishes. A cancelled extraction does nothing.
Otherwise a countdown of 30 seconds, *The computer will be shut down in N
seconds!*, gives a Cancel button before the action. On Linux OAC asks systemd
(`systemctl poweroff`, `reboot`, `hibernate`); on Windows it runs `shutdown`;
on macOS it asks System Events to shut down or restart. Hibernate is not
offered on macOS. If the system refuses, OAC says so.

In the virtual workspace the computer is never shut down: after the countdown,
the status bar says what would have happened. Tests replace the system action
with one that fails the test.

The status report opens with **Track status and errors** (**Range status and
errors** for a range), the log, and EAC's buttons in EAC's order: **Possible
Errors**, **Create Log** and, on the right, **OK**. An available CTDB repair is under
**Repair options**. Expanding those options does not restart extraction;
starting a repair keeps the options visible until its worker finishes.
**Possible Errors → Glitch Removal** prepares an editable copy of the selected
saved audio with the existing repair preview. The original extraction and log
remain unchanged; Save requires another filename. **Inspect audio** stays read-only.

## Verification and options

- AccurateRip remains controlled by Drive Options → Offset / Speed. F8 testing
  calculates its checksums and reports the actual verification result.
- CTDB verification and repair options are in OAC Options → Audio Plugins.
  The Test-only command does not invoke CTDB or append an unused CTDB log section.
  Copy and Test & Copy retain the normal whole-disc verification and repair path.
- CUE creation for track files is in OAC Options → Tools. Image commands always
  retain their image/CUE mapping. Gap discovery runs before planning when needed.
- Saved response files remain supported by the engine's explicit plan inputs.
  They are not configuration controls in the everyday progress window.
- Virtual discs use the ordinary engine and closed local service transport.
  No synthetic disc requests are sent to public verification services.

The native engine still finishes its verification before delivering the completed
job. It uses frozen service responses and independent per-pass results. EAC's
original Windows plugin timing is not reproduced: its CTDB completion form runs
inside plugin finalization, while native AccurateRip postprocessing runs after
the progress dialog closes. The original plugin's submission, power-down and
command-line auto-close behavior is outside this UI correction. No automatic
submission was added.

## Validation

Qt integration tests cover automatic F8 execution, no folder picker, the selected
track fallback, CRC preservation, real AccurateRip on the virtual disc, no CTDB
lookup during Test, optional results, cancellation and Skip. Core regressions
exercise skipped Test/Copy passes, subsequent tracks, WAV/FLAC publication, missing
CUE targets, CTDB coverage and late skip requests. Timing tests use an explicit
clock. `scripts/render_test_flow.py` captures real virtual-disc progress using
isolated temporary settings and output.
