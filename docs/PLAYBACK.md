# Playback and audition

Highlight tracks and press Play. Playback follows displayed row order; extraction
checkboxes are independent. With no highlighted audio, Play uses all displayed
audio tracks. Adjacent ranges form a continuous stream. Data and intersession
areas are excluded. Playback includes the audio track before a same-session
data track once that data track's pregap is known, or once gap detection has
left it open and the data boundary is assumed. The track then ends 150 sectors
before the data track; see [disc layout](DISC_LAYOUT.md).

Pause releases the disc session after an outstanding native read settles. Resume
reopens it against the original media identity. Stop, seeking, disc replacement
and shutdown cancel obsolete reads and discard queued sound. A seek cannot open a
replacement session until both old workers have settled. The hardware layer's
per-drive lock remains the final ownership check.

A pending drive handoff disables transport and seeking, including queued keyboard
and mouse events. An explicit Stop cannot be undone by a late seek or output
device change. Shutdown keeps retrying each worker stage until playback, task
dialogs and extraction have all released their work.

The slider represents the selected playlist, including noncontiguous selections.
It uses sector positions, with one-third-second keyboard steps and ten-second page
steps. Previous restarts a track after three seconds, otherwise selects its
predecessor. Next advances the playlist; passing either end stops. Forward and
reverse toggle scanning in five-second jumps every half-second. This preserves
EAC's scanning interaction without reproducing its backend timing or crossfades.

**OAC → Playback Options** selects an output and listening volume. It shares the
editor's dB volume control and mute button. 0 dB is unattenuated; new preferences
start at that level, and previously saved volume choices remain in effect. Volume
affects only listening, not the PCM or its dynamic range. The controller saves
changes from either view, including pending changes at shutdown. The stored
0–100 preference retains its quadratic mapping to linear gain.
System default resolves when a new
playback run opens. An explicitly selected unavailable output produces an error;
it does not silently choose another device. Output changes discard the old queue
and reopen at the current playback position. Extraction settings and PCM are not
modified by listening controls.

**Copy Range** previews its selected interval using the same service and saved
sample correction. Its displayed sector endpoints are inclusive; playback and
extraction receive an exclusive end. Accepting releases audition, then opens
Save As and starts extraction. See [range and index extraction](RANGE_EXTRACTION.md).

**Status and Error Messages → Possible Errors** opens saved audio when the Copy
pass has suspicious positions or needed rereads, Test/Copy CRCs differ, or the
Copy checksum mismatches AccurateRip. Each entry states its reasons: suspicious
positions and audio recovered by rereading are named separately. Checksum
mismatches offer the track without claiming an exact error position.

A track item plays that track's saved interval, including within an image. Child
items add two seconds of context around the mapped `suspicious_ranges` and
`reread_ranges`; overlapping intervals are merged. Read correction, output spans
and image offsets are accounted for. WAV, FLAC, MP3, ALAC and Opus use the same
output path. Audio written with suspicious positions is published, so it can be
auditioned like any other output. No file is synthesized or retained solely for audition,
and unavailable output is not replaced by a drive reread. Listening does not
change checksums, verification or extraction logs.

## Boundaries

- `core/playback/` contains Qt-free playlist arithmetic, a source interface, a
  nonblocking output interface and a bounded single-producer PCM buffer.
- `playback/disc.py` uses the normal `AudioDrive` session and `read_samples` path.
  Physical and demo hardware use this same adapter. Listening uses sequential
  reads; it does not claim secure recovery or verification.
- `audiofiles/source.py` validates saved audio geometry and is shared with CUE
  splitting. FLAC decoding uses the
  already bundled reference executable and existing cancellable process owner.
  It streams into the bounded buffer; it does not decode an album into memory.
- `playback/service.py` owns the lifecycle on the UI thread. A separate Python
  reader thread owns each source session. The output QObject lives in a dedicated
  QThread event loop and never waits for drive or file I/O.
  Once both workers finish, stopped or failed playback releases its source and
  playlist. Pause retains them for resume. This also releases temporary editor
  audio when the document closes, unless the editing clipboard still uses it.
- `playback/output_worker.py` pumps bounded chunks into a `PcmOutput`. The Qt
  adapter owns QAudioSink, its writable QIODevice and device notifications.
  Buffered input is limited to two seconds, plus one 8192-frame pending chunk and
  the requested 500 ms output buffer. Qt may choose a different native buffer
  size. A precise 10 ms worker timer refills the available space, with at most
  eight writes per call. It does not depend on GUI event delivery.
  Initial playback and recovery from starvation wait for 250 ms of input, or the
  remaining audio when shorter. Reaching EOF starts a shorter final buffer
  immediately. Cancellation remains effective under backpressure. Empty input is
  buffering, not completion; true EOF must drain.
- `playback/output_status.py` shares one current output reading. Each worker
  update replaces that reading instead of queuing a progress event. The service
  polls it every 33 ms and emits `position_changed` separately from state changes.
  Editor and comparison playheads can read `current_position()` at their own
  refresh rate without refreshing unrelated controls.
- `ui/playback_controller.py` handles toolbar presentation and asynchronous
  handoff. Extraction, discovery and drive configuration stop playback before
  opening a drive operation. Playback cannot interrupt a reserved extraction
  session. Once the engine enters its post-session encoding phase, the playback
  gate no longer reserves that drive.

Output positions start from Qt's processed-frame counter. The display clock
advances continuously between readings, capped at audio already submitted. Native
counters advance in blocks; snapping the displayed position to each reading makes
the cursor alternate between slow and fast motion, especially at close zoom.
Instead, each reading gently adjusts the display rate toward the measured position
over one second, limited to ±2% of the nominal 44,100 frames per second. This changes
only the cursor clock, never the audio rate or samples. Editor and comparison views
animate from one timer; the service's position notifications update them directly
only when that timer is stopped, such as a paused seek.
Buffering freezes the position. Pause records the actual processed count before
resetting the output, so resume does not skip queued audio. A new run resets the
display clock. This is not a measurement of the DAC's speaker clock. Queued output
from an obsolete run is discarded using `reset()`; Qt's `stop()` may synchronously
drain on macOS/Linux and is unsuitable for immediate seeks.

Qt Multimedia loads lazily: missing native audio libraries cannot prevent the
rest of the app or the headless engine from starting. Debian/Ubuntu packaging and
CI include `libpulse0`; a desktop audio service is also needed for actual Linux
sound. The adapter requests shared-mode stereo 44.1 kHz/16-bit PCM and reports an
unsupported output explicitly. There is no exclusive DAC mode, new resampler,
playback DSP or additional decoder dependency in this milestone.

## Reference behavior and validation

Native calls were checked against Qt's
[QAudioSink documentation](https://doc.qt.io/qt-6/qaudiosink.html) and
[QtAudio enums](https://doc.qt.io/qtforpython-6/PySide6/QtMultimedia/QtAudio.html).
PySide6 6.12 returns `QtAudio` enums; the deprecated `QAudio` enum objects compare
differently despite displaying the same names.

`tests/playback/` covers deterministic PCM selection, bounded buffering, pause,
latest-seek behavior, delayed native reads, source/output failure, underruns,
media replacement, transfer limits, WAV/FLAC ranges, corrected audition mapping,
virtual UI controls and Test-pass handoff. A muted native macOS output smoke test
processed and drained 22,050 frames. `scripts/render_playback.py` captures the real
virtual playback UI through a muted native sink. Linux container checks exercise
the lifecycle and UI with deterministic outputs, plus unavailable native output.
Physical CD playback and audible Windows/Linux validation remain hardware work;
no such validation is claimed here.

Timing tests use a clocked output to check full refills after delayed pump calls,
exact submitted PCM, short-source startup, starvation, coarse native counters and
GUI stalls without accumulating obsolete positions. A muted macOS stress probe
also ran eight 150 ms GUI-thread stalls while holding the GIL. The native sink
reported no post-start idle transition or output error. Repeating that probe with
a 100 ms buffer also passed, so the native probe establishes stability under that
load, not an audible comparison or proof that buffer size alone solves crackles.

A/B/C gap retrieval and selectable discovery accuracy are implemented separately;
see [disc layout discovery](DISC_LAYOUT.md). Gap-silence analysis and audition reuse this service; see [gap testing](GAP_SILENCE.md).

## Output meters

The editor displays vertical L/R peak meters beside its volume fader. The output
worker measures bounded 10 ms windows using the existing native PCM kernel and
releases their peaks as the device consumes them. The meter does not read the
source, modify samples or trigger waveform/spectrogram analysis. A single peak
pair retains short transients between UI updates; it does not queue progress
messages. The UI refreshes only the meter at 30 Hz, with a one-second peak hold,
decay and click-to-reset clipping indicators. Levels include listening attenuation
and are dBFS sample peaks, not loudness or intersample true-peak measurements.

## Pre-emphasis

Disc and file playback use the shared 50/15 µs filter for resolved emphasized
intervals, before ReplayGain and volume. Seeking reads a bounded filter lead-in;
editor snapshots keep intervals with their audio through edits. Unknown and
conflicting indications do not trigger filtering. See
[Pre-emphasis](PRE_EMPHASIS.md) for detection and saved-file limitations.
