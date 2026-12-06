# Recording, copying and calibration UI baseline

This comparison uses the EAC 1.8 dialog layouts and command behaviour. EAC was
not run on a physical input device or recorder during this pass.

## Record WAV

EAC's recording dialog has a compact **Record information** group beside two
input meters. Its controls select a target, start and stop recording, and
determine the last recording's peak.

OAC now uses that arrangement. The panel shows recorded time and space, free
space and available recording time, filename and measured peaks. Input and
format selection live in **Input options**. Completed-file peak analysis was
missing and now runs on a worker through the shared PCM reader. Disk-space
queries also run on a worker. The available-time estimate respects both disk
space and the RIFF WAV limit.

Retained OAC differences:

- Capture, including the microphone permission request, starts only after
  **Start input** or **Record**. EAC opened input while opening the dialog.
- Supported mono/stereo formats, pause, optional monitoring, editor and encoder
  actions remain available. These use the existing services.
- Stop closes and validates the recording. EAC kept capture running for the
  meters after Stop. OAC stops capture, reports input errors and cancels
  safely.
- The recording window is a separate document window. Input options affect
  only that window, and unrelated work stays available in the main app.

## Loop Record WAV

EAC's loop recording starts with a separate memory/time setup dialog. It comes
before the filename choice and the same recording panel. Start freezes the
preceding audio and appends the capture that follows.

OAC opens its loop input/history settings first, then uses the same compact
recording panel. **Start input** collects preceding audio, and **Record**
commits it and continues recording. The panel shows the history actually
available.

The duration selector uses seconds and the existing 64 MiB limit. EAC uses a
memory slider. OAC saves only the audio it received. EAC fills history it never
received with a zero-filled prefix. Stopping, cancellation and publication keep
the existing checked-file behavior.

## Copy Audio CD

EAC shows Writer Drive Selection, followed by CD Write Options. The CD Write
dialog shows progress.

OAC's copy document now separates **Read source CD** from **Write copy**.
**Write copy** opens the shared CD Write Options window. The source read and
the disc write each open the shared progress window with cancellation. Progress
closes after the worker settles, and an ordinary write then opens its
completion message. The source-copy screen no longer shows speed, offsets or
metadata options. Opening or cancelling the write options never starts a write.

OAC keeps saved-copy reuse and explicit disposal of the retained image. Source
reads keep the configured read limits, cooling, gap discovery and verification.
The source drive stays selected in the main window, and the copy window selects
the recorder. Recording still uses the native DAO backend, and the window
offers no unimplemented write-mode choices. Progress shows only measured
values. It shows no invented buffer percentages or estimated recorder
throughput.

## Writer-offset calibration

OAC's explicit test receipt and multi-window measurement are its own workflow.
They do not claim to reproduce an EAC calibration dialog byte-for-byte.

EAC's offset-test burn uses its compact **CD Write** dialog, which is smaller
than the full ordinary-writing dialog. It shows Done, estimated remaining time
and Cancel. OAC now selects that compact form for the actual test burn. When
the remaining time is unmeasured, the window leaves it unspecified and does not
infer it from simulated progress. The compact burn window closes after recorder
cleanup, as EAC's does. Its outcome, including any failure, stays in the
calibration window.

The measurement route uses the **Measure Test Disc** dialog. OAC now has a
separate compact analysis window fed by its actual reader job. The window shows
the identified test disc, the measured combined sample offset and the completed
section count. It does not reuse the old timer-driven UI preview. EAC's dialog
also shows overreading fields. This calibration service does not measure
overreading, so OAC omits those fields. Saving the resulting writer correction
remains an explicit action in the calibration window. The analysis window stays
open with **OK** after the reader settles. EAC's **Apply** stores a read
correction, which differs from the writer correction derived here. OAC keeps
**Save correction** in the calibration window, which requires a known reader
correction and a matching writer identity.

The window is now compact and staged. **Write test disc** groups the recorder,
available media, speed and the write action. **Measure test disc** groups the
saved test, reader, measurement action and results. The labels are left
aligned. Sample units follow the measured numbers. **Save correction** remains
explicit. Virtual insertion and tray controls live in a secondary
**Virtual disc** window. The eligible stage action is the default button.
Refresh and saved-test controls never become the default. Writing asks for
confirmation before the test starts.

OAC still writes the test with zero correction. An unknown reader correction
cannot produce a saved writer correction. Saved results stay tied to the
original recorder identity and firmware. The presentation changes left worker
cancellation and device cleanup unchanged.

## Verification

Qt tests run normal and loop Record → Stop → Editor → Encode, last-recording
peak analysis, background storage queries, setup visibility and shutdown while
workers are active. Recording samples and 16/32-bit peak measurements have
independent expectations. Copy tests read the virtual disc, cancel and reopen
the write options, write and compare the resulting disc, and keep the saved
image. Calibration tests burn, measure and save with a virtual recorder,
including unknown reader correction, restarted tests, failed reads and
cancelled measurement. Analysis cancellation waits for reader cleanup, and a
failed second measurement clears the earlier displayed result. Native macOS
captures check the actual write and measurement dialogs, including wrapped
failure text and progress-bar geometry.

The screens were rendered and checked after the restructuring. These checks
establish the UI and virtual service paths. They do not replace hardware
validation.
