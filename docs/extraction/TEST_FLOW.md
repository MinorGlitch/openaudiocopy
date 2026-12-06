# Testing and extraction window

The Test Selected Tracks command starts the worker as soon as the progress
window opens. It asks for no audio destination and shows no second Start
button. With no tracks checked, it selects all audio tracks. Test history and
the native log go to the current library's `test-results` directory, also in
the isolated virtual library. Test never creates audio files.

The track window has Test/Copy Track, track title or filename, Track Progress,
Total Progress, Status, Skip Track and Cancel. The range and image variant has
one Progress group and Cancel. Time, speed and estimates come from monotonic
time and actual job progress. Audio position uses minutes, seconds and
hundredths derived from CD sectors. The displayed CD reading speed excludes
file-writing work. The error-correction display shows the rereading rounds a
block has used. Verification results are reported separately.

Skip Track asks EAC's question, *Do you really want to skip this track?*, and
interrupts the current pass cooperatively. A request is bound to its track and
Test/Copy pass, so a question left open cannot skip a later track. As in EAC,
Test & Copy goes on to Copy after a skipped Test. The job discards the skipped
PCM and records no checksum for the skipped pass. Incomplete CTDB results
cannot verify or repair that pass. The job publishes no CUE sheet that would
reference a skipped output. An image job cannot skip individual tracks.

Cancel, Escape and closing the window ask *Do you really want to cancel
extraction?* first, and No leaves the extraction running. When the system ends
the application with a terminate or interrupt signal, the extraction is
cancelled without asking. Cancel stops the whole job and waits for the worker
to clean up.

When the run ends the progress window closes. As in EAC, the status report
(Status and Error Messages) then opens when General → Show status dialog after
extraction is enabled. Shutdown never opens a new result window. A Test run
updates the Test CRC and keeps a previous Copy CRC. A Copy run keeps a previous
Test CRC.

### Shut down, restart or hibernate when finished

With General → **On extraction offer the possibility to** ticked, the progress
window has a box that shuts down, restarts or hibernates the computer when the
extraction finishes, whichever action is chosen there. After a cancelled
extraction nothing happens. Otherwise a 30-second countdown, *The computer will
be shut down in N seconds!*, offers a Cancel button before the action. On Linux
OAC asks systemd through `systemctl poweroff`, `reboot` or `hibernate`. On
Windows it runs `shutdown`. On macOS it asks System Events to shut down or
restart, and Hibernate is not offered. If the system refuses, OAC says so.

In the virtual workspace OAC never shuts the computer down. After the
countdown, the status bar says what would have happened. Tests replace the
system action with one that fails the test.

The status report opens with **Track status and errors**, or **Range status and
errors** for a range, then the log and EAC's buttons in EAC's order: **Possible
Errors**, **Create Log** and, on the right, **OK**. An available CTDB repair is
under **Repair options**. Expanding those options only shows them, and the
extraction does not restart. Once a repair starts, the options stay visible
until its worker finishes. **Possible Errors → Glitch Removal** prepares an
editable copy of the selected saved audio with the repair preview. The original
extraction and log stay unchanged, and Save needs a different filename.
**Inspect audio** is read-only.

## Verification and options

- Drive Options → Offset / Speed controls AccurateRip. Testing with F8
  calculates its checksums and reports the actual verification result.
- CTDB verification and repair options are in OAC Options → Audio Plugins.
  The Test-only command does not run CTDB and adds no CTDB log section.
  Copy and Test & Copy keep the normal whole-disc verification and repair path.
- CUE creation for track files is in OAC Options → Tools. Image commands always
  keep their image and CUE mapping. Gap discovery runs before planning when
  needed.
- The engine still accepts saved response files as explicit plan inputs. The
  everyday progress window has no control for them.
- Virtual discs use the ordinary engine and the closed local service transport.
  No synthetic disc request reaches a public verification service.

The native engine still finishes its verification before it delivers the
completed job. It uses frozen service responses and independent per-pass
results. OAC does not reproduce the timing of EAC's original Windows plugin.
Its CTDB completion form runs inside plugin finalization, while native
AccurateRip postprocessing runs after the progress dialog closes. The original
plugin's submission, power-down and command-line auto-close behavior is outside
the scope of this window. OAC submits nothing automatically.

## Validation

Qt integration tests cover automatic F8 execution, the absence of a folder
picker, the selected-track fallback, CRC preservation, real AccurateRip on the
virtual disc, no CTDB lookup during Test, optional results, cancellation and
Skip. Core regression tests cover skipped Test/Copy passes, subsequent tracks,
WAV and FLAC publication, missing CUE targets, CTDB coverage and late skip
requests. Timing tests use an explicit clock. `scripts/render_test_flow.py`
captures progress from a real virtual-disc run, with isolated temporary
settings and output.
