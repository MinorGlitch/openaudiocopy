# Playback and audition

Highlight tracks and press Play. Playback follows the displayed row order and
ignores the extraction checkboxes. With no highlighted audio, Play uses all
displayed audio tracks. Adjacent ranges form a continuous stream. Playback
skips data and intersession areas. It includes the audio track before a
same-session data track once that data track's pregap is known, or once gap
detection has left it open and the data boundary is assumed. The track then
ends 150 sectors before the data track. See
[disc layout](../extraction/DISC_LAYOUT.md).

Pause releases the disc session after an outstanding native read settles.
Resume reopens it against the original media identity. Stop, seeking, disc
replacement and shutdown cancel obsolete reads and discard queued sound. A seek
cannot open a replacement session until both old workers have settled. The
hardware layer's per-drive lock remains the final ownership check.

A pending drive handoff disables transport and seeking, including queued
keyboard and mouse events. A late seek or output device change cannot undo an
explicit Stop. Shutdown keeps retrying each worker stage until playback, task
dialogs and extraction have all released their work.

The slider represents the selected playlist, including noncontiguous
selections. It uses sector positions, with one-third-second keyboard steps and
ten-second page steps. After three seconds into a track, Previous restarts that
track. Before that, it selects the previous track. Next advances the playlist,
and passing either end stops playback. Forward and reverse toggle scanning in
five-second jumps every half-second. This keeps EAC's scanning interaction. OAC
does not reproduce EAC's backend timing or crossfades.

**OAC → Playback Options** selects an output and the listening volume. It
shares the editor's dB volume control and mute button. 0 dB is unattenuated.
New preferences start at that level, and previously saved volume choices stay in
effect. Volume affects only listening. The PCM and its dynamic range stay
unchanged. The controller saves changes from either view, including pending
changes at shutdown. The stored 0 to 100 preference keeps its quadratic mapping
to linear gain. System default resolves to a device when a new playback run
opens. An explicitly selected output that is unavailable produces an error, and
playback does not silently switch to another device. An output change discards
the old queue and reopens at the current playback position. Listening controls
do not modify extraction settings or PCM.

**Copy Range** previews its selected interval through the same service and
saved sample correction. Its displayed sector endpoints are inclusive, and
playback and extraction receive an exclusive end. Accepting releases audition,
then opens Save As and starts extraction. See
[range and index extraction](../extraction/RANGE_EXTRACTION.md).

**Status and Error Messages → Possible Errors** opens saved audio when the Copy
pass has suspicious positions or needed rereads, the Test and Copy CRCs differ,
or the Copy checksum mismatches AccurateRip. Each entry states its reasons and
names suspicious positions and audio recovered by rereading separately. A
checksum mismatch offers the whole track and claims no exact error position.

A track item plays that track's saved interval, including within an image.
Child items add two seconds of context around the mapped `suspicious_ranges` and
`reread_ranges`, and overlapping intervals merge. The mapping accounts for read
correction, output spans and image offsets. WAV, FLAC, MP3, ALAC and Opus use
the same output path. OAC publishes audio written with suspicious positions, so
the user can audition it like any other output. OAC creates or keeps no file
only for audition. When the output is unavailable, OAC does not reread the
drive in its place. Listening does not change checksums, verification or
extraction logs.

## Boundaries

- `core/playback/` contains Qt-free playlist arithmetic, a source interface, a
  nonblocking output interface and a bounded single-producer PCM buffer.
- `playback/disc.py` uses the normal `AudioDrive` session and `read_samples`
  path. Physical and demo hardware use this same adapter. Listening uses
  sequential reads and claims no secure recovery or verification.
- `audiofiles/source.py` validates saved audio geometry and is shared with CUE
  splitting. FLAC decoding uses the already bundled reference executable and
  the existing cancellable process owner. It streams into the bounded buffer and
  never decodes a whole album into memory.
- `playback/service.py` owns the lifecycle on the UI thread. A separate Python
  reader thread owns each source session. The output QObject lives in a
  dedicated QThread event loop and never waits for drive or file I/O. Once both
  workers finish, stopped or failed playback releases its source and playlist.
  Pause keeps them for resume. This also releases temporary editor audio when
  the document closes, unless the editing clipboard still uses it.
- `playback/output_worker.py` pumps bounded chunks into a `PcmOutput`. The Qt
  adapter owns QAudioSink, its writable QIODevice and device notifications.
  Buffered input is limited to two seconds, plus one 8192-frame pending chunk
  and the requested 500 ms output buffer. Qt may choose a different native
  buffer size. A precise 10 ms worker timer refills the available space, with at
  most eight writes per call, independently of GUI event delivery. Initial
  playback and recovery from starvation wait for 250 ms of input, or for the
  remaining audio when that is shorter. Reaching EOF starts a shorter final
  buffer immediately. Cancellation stays effective under backpressure. Empty
  input means buffering. Playback completes only at a true EOF, after the output
  drains.
- `playback/output_status.py` shares one current output reading. Each worker
  update replaces that reading, and no progress events queue up. The service
  polls it every 33 ms and emits `position_changed` separately from state
  changes. Editor and comparison playheads can read `current_position()` at
  their own refresh rate without refreshing unrelated controls.
- `ui/playback_controller.py` handles toolbar presentation and asynchronous
  handoff. Extraction, discovery and drive configuration stop playback before
  they open a drive operation. Playback cannot interrupt a reserved extraction
  session. Once the engine enters its post-session encoding phase, the playback
  gate no longer reserves that drive.

Output positions start from Qt's processed-frame counter. The display clock
advances continuously between readings, capped at the audio already submitted.
Native counters advance in blocks. Snapping the displayed position to each
reading would make the cursor alternate between slow and fast motion,
especially at close zoom. Each reading therefore adjusts the display rate
toward the measured position over one second, limited to ±2% of the nominal
44,100 frames per second. This changes only the cursor clock, never the audio
rate or samples. Editor and comparison views animate from one timer. The
service's position notifications update them directly only while that timer is
stopped, for example during a paused seek. Buffering freezes the position. Pause
records the actual processed count before it resets the output, so resume does
not skip queued audio. A new run resets the display clock. This clock does not
measure the DAC's speaker clock. The worker discards queued output from an
obsolete run with `reset()`. Qt's `stop()` may drain synchronously on
macOS/Linux, which makes it unsuitable for immediate seeks.

Qt Multimedia loads lazily, so missing native audio libraries cannot prevent
the rest of the app or the headless engine from starting. Debian/Ubuntu
packaging and CI include `libpulse0`. Actual Linux sound also needs a desktop
audio service. The adapter requests shared-mode stereo 44.1 kHz/16-bit PCM and
reports an unsupported output explicitly. This milestone adds no exclusive DAC
mode, new resampler, playback DSP or additional decoder dependency.

## Reference behavior and validation

The native calls were checked against Qt's
[QAudioSink documentation](https://doc.qt.io/qt-6/qaudiosink.html) and
[QtAudio enums](https://doc.qt.io/qtforpython-6/PySide6/QtMultimedia/QtAudio.html).
PySide6 6.12 returns `QtAudio` enums. The deprecated `QAudio` enum objects
display the same names but compare differently.

`tests/playback/` covers deterministic PCM selection, bounded buffering, pause,
latest-seek behavior, delayed native reads, source/output failure, underruns,
media replacement, transfer limits, WAV/FLAC ranges, corrected audition
mapping, virtual UI controls and Test-pass handoff. A muted native macOS output
smoke test processed and drained 22,050 frames. `scripts/render_playback.py`
captures the real virtual playback UI through a muted native sink. Linux
container checks run the lifecycle and UI with deterministic outputs, plus
unavailable native output. Physical CD playback and audible Windows/Linux
validation remain hardware work. This document claims no such validation.

Timing tests use a clocked output. They check full refills after delayed pump
calls, exact submitted PCM, short-source startup, starvation, coarse native
counters and GUI stalls without accumulating obsolete positions. A muted macOS
stress probe also ran eight 150 ms GUI-thread stalls while holding the GIL. The
native sink reported no post-start idle transition or output error. The same
probe with a 100 ms buffer also passed. The native probe therefore shows
stability under that load. It is not an audible comparison, and it does not
prove that buffer size alone fixes crackles.

A/B/C gap retrieval and selectable discovery accuracy have a separate
implementation. See [disc layout discovery](../extraction/DISC_LAYOUT.md).
Gap-silence analysis and audition reuse this service. See
[gap testing](../extraction/GAP_SILENCE.md).

## Output meters

The editor displays vertical L/R peak meters beside its volume fader. The
output worker measures bounded 10 ms windows with the existing native PCM
kernel and releases their peaks as the device consumes them. The meter does not
read the source, modify samples or trigger waveform/spectrogram analysis. A
single peak pair holds short transients between UI updates, and the worker
queues no progress messages for it. The UI refreshes only the meter at 30 Hz,
with a one-second peak hold, decay and click-to-reset clipping indicators.
Levels include listening attenuation. They are dBFS sample peaks and do not
measure loudness or intersample true peaks.

## Pre-emphasis

Disc and file playback apply the shared 50/15 µs filter to resolved emphasized
intervals, before ReplayGain and volume. Seeking reads a bounded filter
lead-in. Editor snapshots keep the intervals with their audio through edits.
Unknown and conflicting indications do not trigger filtering. See
[Pre-emphasis](../extraction/PRE_EMPHASIS.md) for detection and saved-file
limitations.
