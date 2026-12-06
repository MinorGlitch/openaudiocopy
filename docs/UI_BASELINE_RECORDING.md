# Recording, copying and calibration UI baseline

This comparison uses the EAC 1.8 dialog layouts and command behaviour. EAC was
not run on a physical input device or recorder during this pass.

## Record WAV

EAC's recording dialog has a compact **Record information** group beside two
input meters. Its controls select a target, start and stop recording, and
determine the last recording's peak.

OAC now uses that arrangement. The panel shows recorded time and space, free space
and available recording time, filename and measured peaks. Input and format
selection live in **Input options**. Completed-file peak analysis was missing and
is now implemented through the shared PCM reader on a worker. Disk-space queries
also run on a worker. The available-time estimate respects both disk space and
the RIFF WAV limit.

Retained OAC differences:

- Capture starts only after **Start input** or **Record**, including microphone
  permission. EAC opened input while opening the dialog.
- Supported mono/stereo formats, pause, optional monitoring, editor and encoder
  actions remain available. These use the existing services.
- Stop closes and validates the recording. EAC kept capture running for meters
  after Stop. OAC stops capture, reports input errors and cancels safely.
- The recording window is a separate document window. Input options affect only
  that window; unrelated work remains available in the main app.

## Loop Record WAV

EAC's loop recording starts with a separate memory/time setup dialog. It
precedes the filename choice and the same recording panel. Start freezes
preceding audio and appends subsequent capture.

OAC opens its loop input/history settings first, then uses the same compact
recording panel. **Start input** collects preceding audio; **Record** commits it
and continues recording. The panel shows the history actually available.

The duration selector uses seconds and the existing 64 MiB limit rather than
EAC's memory slider. Only received audio is saved. Unreceived history is not
replaced with the zero-filled prefix used by EAC. Stopping, cancellation and
publication keep the existing checked-file behavior.

## Copy Audio CD

EAC shows Writer Drive Selection, followed by CD Write Options. The CD Write
dialog shows progress.

OAC's copy document now separates **Read source CD** from **Write copy**.
**Write copy** opens the shared CD Write Options window. The source read and disc
write each open the shared progress window with cancellation. Progress closes
after the worker settles; an ordinary write opens its completion message.
Speed, offsets and metadata options no longer occupy the source-copy
screen. No write occurs merely by opening or cancelling its options.

OAC retains saved-copy reuse and explicit disposal of the retained image. Source
reads retain configured read limits, cooling, gap discovery and verification.
The source drive remains selected in the main window; the copy window selects
the recorder. Recording still uses the native DAO backend rather than offering
unimplemented write-mode choices. Progress contains measured values, not invented
buffer percentages or estimated recorder throughput.

## Writer-offset calibration

OAC's explicit test receipt and multi-window
measurement are its own workflow, not a claim to reproduce an EAC calibration
dialog byte-for-byte.

The offset-test burn uses EAC's compact **CD Write** dialog, not the full
ordinary-writing dialog. It shows Done, estimated remaining time and Cancel. OAC
now selects that compact form for the actual test burn. An unmeasured remaining
time stays unspecified rather than being inferred from simulated progress. The
compact burn window closes after recorder cleanup, as EAC's does. Its
outcome remains in the calibration window, including failures.

The measurement route uses the **Measure Test Disc** dialog. OAC now has a separate
compact analysis window fed by its actual reader job, with the identified test
disc, measured combined sample offset and completed section count. It does not
reuse the old timer-driven UI preview. EAC's dialog also shows
overreading fields; this calibration service does not measure overreading, so
those fields are omitted. Saving the resulting writer correction remains an
explicit action in the calibration window. The analysis window remains open with
**OK** after the reader settles. EAC's **Apply** stores a read correction; that
is not the writer correction derived here. OAC keeps **Save correction** in the
calibration window, where a known reader correction and matching writer identity
are required.

The window is now compact and staged. **Write test disc** groups recorder,
available media, speed and the write action. **Measure test disc** groups the
saved test, reader, measurement action and results. The labels are left aligned;
sample units follow measured numbers. **Save correction** remains explicit.
Virtual insertion and tray controls live in a secondary **Virtual disc** window.
The eligible stage action is the default button; refresh and saved-test controls
do not acquire that role. Writing asks for confirmation before starting the test.

The test is still written with zero correction; an unknown reader correction
cannot produce a saved writer correction. Saved results remain tied to the
original recorder identity and firmware. Worker cancellation and device cleanup
are unchanged by the presentation changes.

## Verification

Qt tests exercise normal and loop Record → Stop → Editor → Encode, last-recording
peak analysis, background storage queries, setup visibility and shutdown while
workers are active. Recording samples and 16/32-bit peak measurements have
independent expectations. Copy tests read the virtual disc, cancel and reopen
write options, write and compare the resulting disc, and retain the saved image.
Calibration tests burn, measure and save with a virtual recorder, including
unknown reader correction, restarted tests, failed reads and cancelled measurement.
Analysis cancellation waits for reader cleanup; a failed second measurement
clears the earlier displayed result. Native macOS captures check actual write and
measurement dialogs, including wrapped failure text and progress-bar geometry.

Screens were rendered and checked after restructuring. These checks establish
the UI and virtual service paths; they do not replace hardware validation.
