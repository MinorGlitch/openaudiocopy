# Audio recording and loop recording

**Tools → Record WAV** opens a separate recording window. **Input options**
selects the input and a supported PCM format. Choose a new WAV filename, then
press **Record**. **Start input** lets you inspect the input levels first.
**Pause** leaves incoming audio out of the file until **Resume**, while the
input and meters keep running. **Stop** saves and checks the WAV. Recording
never overwrites an existing file.

**Tools → Loop Record WAV** first opens the input and preceding-audio settings.
Close those settings and choose **Start input**. The window then keeps a
rolling history of the preceding audio. **Record** saves that history and
continues recording until Stop. The history display shows how much audio is
actually available. Stopping before Record discards the history. History is
limited to 600 seconds and 64 MiB, so higher sample rates and wider samples
allow a shorter duration.

The main window groups the recorded time, recorded space, available recording
time and filename beside the stereo input meters. A worker measures free disk
space, and the available time also respects the WAV size limit. After saving,
**Determine recording peak level** scans the completed WAV off the UI thread and
shows each channel's sample peak in dBFS. It does not modify the recording.

**Listen through playback output** is optional and starts off. It uses the
output and listening volume selected in Playback Options. Listening volume does
not change the saved samples. The meters show input peaks before listening
volume is applied. A monitoring failure stops listening and leaves capture
running. Use headphones so speaker output does not feed back into a
microphone.

After saving, **Open in editor** opens the recording in the existing editor.
**Encode** uses the existing output presets, queue and output checks. These
processing paths currently use CD PCM, 44.1 kHz stereo 16-bit. Recording itself
can keep supported mono/stereo 16- or 32-bit integer input up to 192 kHz in
WAV. For other recorded formats, the editor offers its existing explicit
conversion to a CD-quality working copy, and the original WAV stays unchanged.
The format choices describe the stream that the operating system delivers. They
do not describe the converter's physical bit depth or guarantee exclusive
hardware access.

## Capture, storage and failures

- `core/recording` owns format settings, status and the bounded history buffer.
- `recording/qt_input.py` implements the input interface with Qt Multimedia.
  Device discovery and capture run off the UI thread. The adapter requests
  microphone permission when the user chooses Start input or Record. Opening the
  window alone never requests it.
- `recording/capture.py` drains the input on a dedicated Qt thread. It
  assembles complete PCM frames and measures peaks. Monitoring uses the existing
  output adapter on that thread. The UI polls status at 25 Hz and does not queue
  every audio buffer through the GUI. Recording commands drain the bytes already
  available when the command arrives, so the regular polling limit does not
  truncate high-rate input.
- `recording/session.py` owns the history and file on a separate writer thread.
  Audio and recording commands share an ordered queue, capped at two seconds of
  PCM and 512 entries. When the queue is full, it reports overflow. It never
  blocks capture or silently accepts dropped audio.
- `recording/files.py` writes a temporary sibling WAV, checks its full PCM with
  the existing native file reader and publishes it without replacing another
  file. The format is ordinary RIFF WAV, limited to just under 4 GiB of audio.

Input disconnection, capture overflow, stalled input and incomplete final
frames are failures. When possible, the session still saves the complete audio
it received and shows it as a partial recording. A write failure does not count
unwritten bytes as audio. A validation or publication failure keeps the working
file and reports its path. Closing the recording window or the application stops
capture and waits for the writer. The UI stays responsive during validation.
**Discard** removes the unfinished take. Recording does not generate drive
extraction or verification logs.

This milestone handles orderly shutdown and partial files. It does not recover
an unfinished recording automatically after a process crash.

## Virtual workspace

Opening either command in the virtual workspace selects **Virtual audio
input**. The ordinary capture and writer services receive deterministic, clocked
PCM from `demo/recording.py`. Choose clean input, disconnection or input
overrun. Faults occur after about two seconds. The workflow needs no
microphone, network service or physical drive. Saved virtual recordings use the
real editor and encoders.

Tests compare saved samples against independently constructed values, including
partial input buffers, history wrap, pause/resume and short writes. They also
cover slow storage, partial recordings, publication conflicts, worker shutdown
and the virtual Record → Editor → Encode workflow. Two independent reviewers
checked the capture/storage paths and the native/UI paths. They found a fault at
the high-rate command boundary. It was fixed and is covered for Stop, Pause and
loop Record. Mock native tests cover overflow, device removal and permission
denial without requesting microphone access.

## EAC behavior and platform checks

In EAC 1.8, loop recording saves the preceding audio, followed by the audio
received after Start.

OAC keeps that sequence. When the history holds less audio than requested, EAC
fills the missing part with silence, and OAC saves only the audio it actually
received. Input and file handling follow OAC's own interfaces.

The native adapter follows
[Qt's audio input contract](https://doc.qt.io/qt-6.12/qaudiosource.html) and
[Qt microphone permissions](https://doc.qt.io/qtforpython-6/PySide6/QtCore/QMicrophonePermission.html).
Input that returns to Idle after Active can mean the capture ring overflowed.
This stays a recording failure even if the input later becomes Active again.
The macOS bundle declares `NSMicrophoneUsageDescription`. Launches from source
may use the OS permission identity of the host Python or terminal application.
Real input devices, OS permission prompts, long recordings and the
Windows/Linux/macOS backends still need physical validation. These tests do not
establish hardware reliability.

See [Recording and copying UI baseline](../ui/BASELINE_RECORDING.md) for the
original dialog layouts, the restored arrangement and the deliberate
cross-platform differences.
