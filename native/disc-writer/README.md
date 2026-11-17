# Native disc writer

A small out-of-process native writer for OpenAudioCopy. macOS uses DiscRecording,
Windows uses IMAPI2 RawCD, and Linux links libburn. There is no .NET, cdrdao runtime
or shell-command construction.

The parent passes a bounded UTF-8 JSON request file as one argument. Windows uses
`wmain` so the request filename can contain Unicode. Protocol version is 1.
Commands are `discover`, `inspect`, `validate`, `write`, `erase`, and the offline
`render-sectors` format probe. Standard output contains one JSON event per line:
progress, warning, and exactly one terminal result/error/cancelled event.
Successful `write` results include `generation`, captured after finalization
before recorder ownership is released. The Python service checks it against the
reader before read-back and before automatic tray movement. If the insertion query fails, the
result still records completion and emits a warning with an empty generation;
read-back and automatic eject/reload are then refused.
Standard input `cancel`, EOF, or a failed standard-output write requests
cooperative cancellation. The helper ignores SIGPIPE on platforms that provide
it, so a closed parent pipe cannot interrupt recorder cleanup. It retains
ownership until finalization or cancellation has settled, including finishing
non-abortable erases. The parent must not kill it to make a dialog disappear.

`validate` checks prepared audio and platform layout/text requirements without
opening a recorder. `render-sectors` returns at most eight sectors from the
Windows DAO stream, allowing tests to decode P/Q/R-W independently without
hardware. Audio is signed 16-bit little-endian stereo at 44.1 kHz, 2352 bytes per
sector. The image begins at LBA −150; the raw stream also includes a synthesized
lead-in from LBA −22650 and a 6750-sector lead-out.

Build with `uv sync` from the workspace. `uv build --all-packages` includes the
helper in its own wheel; PyInstaller treats it as a native binary. The CMake build
uses the platform SDK and compiles the pinned libburn archive on Linux. The
archive and JSON header provenance are recorded beside their sources in `vendor/`.

Enable `OAC_WRITER_TESTS` in CMake to build platform contract tests. A simulated
recorder exercises the production entry point with closed input/output pipes,
checking cancellation, finalization and cleanup for writes and erases. macOS runs
the production callback with varying buffer capacities and Apple's offline
`DRTrackSpeedTest`; Windows checks the COM capability arrays. None of these tests opens
a recorder. `ctest --test-dir <build-directory> --output-on-failure` runs them.

License: OpenAudioCopy code is GPL-3.0-only. nlohmann/json is MIT. libburn is
GPL-2.0-or-later. These notices are included in the wheel and application bundle.
