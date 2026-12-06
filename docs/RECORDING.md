# Audio recording and loop recording

**Tools → Record WAV** opens a separate recording window. **Input options** selects
the input and supported PCM format. Choose a new WAV filename, then press **Record**. **Start input**
lets you inspect the input levels first. **Pause** omits incoming audio until
**Resume**; the input and meters continue running. **Stop** saves and checks the WAV.
Existing files are never overwritten.

**Tools → Loop Record WAV** first opens the input and preceding-audio settings.
Close those settings and choose **Start input**. It keeps a rolling history
of the preceding audio. **Record** saves that history and continues recording until
Stop. The history display shows how much audio is actually available. Stopping
before Record discards the history. History is limited to 600 seconds and 64 MiB;
higher sample rates and wider samples require a shorter duration.

The main window groups the recorded time, recorded space, available recording
time and filename beside the stereo input meters. Free disk space is measured in
a worker; available time also respects the WAV size limit. After saving,
**Determine recording peak level** scans the completed WAV off the UI thread and
shows each channel's sample peak in dBFS. It does not modify the recording.

**Listen through playback output** is optional and off initially. It uses the
output and listening volume selected in Playback Options. Listening volume does
not change the saved samples. The meters show input peaks before listening volume.
Monitoring failure stops listening without stopping capture. Use headphones to
avoid feeding speaker output back into a microphone.

After saving, **Open in editor** opens the recording in the existing editor.
**Encode** uses the existing output presets, queue and output checks. These
processing paths currently use CD PCM, 44.1 kHz stereo 16-bit. Recording itself can
preserve supported mono/stereo 16- or 32-bit integer input up to 192 kHz in WAV.
For other recorded formats, the editor offers its existing explicit conversion
to a CD-quality working copy. The original WAV remains unchanged. The format
choices describe the stream delivered by the operating system, not the converter's
physical bit depth or a guarantee of exclusive hardware access.

## Capture, storage and failures

- `core/recording` owns format settings, status and the bounded history buffer.
- `recording/qt_input.py` implements the input interface with Qt Multimedia.
  Device discovery and capture run off the UI thread. Microphone permission is
  requested on a user's Start input or Record action, never merely by opening
  the window.
- `recording/capture.py` drains the input on a dedicated Qt thread. It assembles
  complete PCM frames and measures peaks. Monitoring uses the existing output
  adapter on that thread. UI updates poll status at 25 Hz, without queuing every
  audio buffer through the GUI. Recording commands drain the bytes already
  available when the command arrives, so high-rate input is not truncated by the
  regular polling limit.
- `recording/session.py` owns the history and file on a separate writer thread.
  Audio and recording commands share an ordered queue. The queue is capped at two
  seconds of PCM and 512 entries. It reports overflow instead of blocking capture
  or silently accepting dropped audio.
- `recording/files.py` writes a temporary sibling WAV, checks its full PCM using
  the existing native file reader and publishes it without replacing another file.
  The format is ordinary RIFF WAV, limited to just under 4 GiB of audio.

Input disconnection, capture overflow, stalled input and incomplete final frames
are failures. Received complete audio is still saved when possible and shown as a
partial recording. A write failure does not count unwritten bytes as audio. A
validation or publication failure retains the working file and reports its path.
Closing the recording window or application stops capture and waits for its writer;
the UI remains responsive during validation. **Discard** explicitly removes the
unfinished take. Recording does not generate drive extraction or verification logs.

This milestone provides orderly shutdown and partial-file handling. It does not
provide automatic recovery of an unfinished recording after a process crash.

## Virtual workspace

Opening either command in the virtual workspace selects **Virtual audio input**.
The ordinary capture and writer services receive deterministic, clocked PCM from
`demo/recording.py`. Choose clean input, disconnection or input overrun. Faults occur
after roughly two seconds. No microphone, network service or physical drive is
needed. Saved virtual recordings use the real editor and encoders.

Tests compare saved samples against independently constructed values, including
partial input buffers, history wrap, pause/resume and short writes. They also cover
slow storage, partial recordings, publication conflicts, worker shutdown and the
virtual Record → Editor → Encode workflow. Two independent reviewers checked the
capture/storage and native/UI paths. Their high-rate command-boundary finding was
fixed and covered for Stop, Pause and loop Record. Mock native tests cover overflow,
device removal and permission denial without requesting microphone access.

## EAC behavior and platform checks

In EAC 1.8, loop recording saves preceding audio, followed by audio received
after Start.

OAC preserves that sequence, but saves only audio actually received, where EAC
fills history it never received with silence. Input and file handling follow
OAC's own interfaces.

The native adapter follows [Qt's audio input contract](https://doc.qt.io/qt-6.12/qaudiosource.html)
and [Qt microphone permissions](https://doc.qt.io/qtforpython-6/PySide6/QtCore/QMicrophonePermission.html).
Input returning Idle after Active can mean the capture ring overflowed; this stays
a recording failure even if input later becomes Active again. The macOS bundle
declares `NSMicrophoneUsageDescription`. Source launches may use the host Python or
terminal application's OS permission identity. Real input devices, OS permission
prompts, long recordings and Windows/Linux/macOS backend behavior still need
physical validation. Tests here do not establish hardware reliability.

See [Recording and copying UI baseline](UI_BASELINE_RECORDING.md) for the
original dialog layouts, restored arrangement and deliberate cross-platform
differences.
