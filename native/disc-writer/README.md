# Native disc writer

A small out-of-process native writer for OpenAudioCopy. macOS uses DiscRecording,
Windows uses IMAPI2 RawCD, and Linux links libburn. There is no .NET, cdrdao runtime
or shell-command construction.

The parent passes a bounded UTF-8 JSON request file as one argument. Windows uses
`wmain` so the request filename can contain Unicode. Protocol version is 1.
Commands are `discover`, `inspect`, `validate`, `write`, `erase`, and the offline
format probes `render-sectors` and, on Linux, `cd-text-packs`. Standard output
contains one JSON event per line: progress, warning, diagnostic, and exactly one
terminal result/error/cancelled event. A diagnostic carries one of the backend
library's own messages (`severity`, `code`, `message`); on Linux these are
libburn's, including each refused SCSI command with its sense data. A recorder
capability in an `inspect` result is `true`, `false`, or `null` when the
recorder gave no answer.
Successful `write` results include `generation`, captured after finalization
before recorder ownership is released. The Python service checks it against the
reader before read-back and before automatic tray movement. If the insertion query fails, the
result still records completion and emits a warning with an empty generation;
read-back and automatic eject/reload are then refused.
Only a `cancel` line on standard input requests cooperative cancellation, and
so do SIGINT, SIGTERM and SIGHUP where they exist. EOF on standard input means
the parent is gone: the helper finishes the operation, closes the disc and
exits, because a CD-R aborted mid-write is ruined. Once standard output fails,
events are dropped; that neither cancels nor interrupts the operation. The
helper ignores SIGPIPE on platforms that provide it, so a closed parent pipe
cannot interrupt recorder cleanup. It retains ownership until finalization or
cancellation has settled, including finishing non-abortable erases, which are
reported as completed. On Linux a cancellation that arrives
after libburn has accepted the last sector is not passed to the drive; the disc
is finished and reported as written, with a warning. The parent must not kill
the helper to make a dialog disappear.

`validate` checks prepared audio and platform layout/text requirements without
opening a recorder. `render-sectors` returns at most eight sectors from the
Windows DAO stream, allowing tests to decode P/Q/R-W independently without
hardware. `cd-text-packs` returns the 18-byte packs libburn would write to the
lead-in. Audio is signed 16-bit little-endian stereo at 44.1 kHz, 2352 bytes per
sector. The image begins at LBA −150; the raw stream also includes a synthesized
lead-in from LBA −22650 and a 6750-sector lead-out.

Build with `uv sync` from the workspace. `uv build --all-packages` includes the
helper in its own wheel; PyInstaller treats it as a native binary. The CMake build
uses the platform SDK and compiles the pinned libburn archive on Linux; its
provenance is recorded in `vendor/libburn-source.json`. nlohmann/json is the Git
submodule `vendor/json` at its v3.12.0 tag; only its single header is used.

Enable `OAC_NATIVE_TESTS` in CMake to build platform contract tests;
`scripts/check_native.py` builds and runs them. A simulated
recorder exercises the production entry point with closed input/output pipes,
checking that a vanished parent lets a write finish, and that an explicit
cancellation, finalization and cleanup work for writes and erases. macOS runs
the production callback with varying buffer capacities and Apple's offline
`DRTrackSpeedTest`; Windows checks the COM capability arrays. None of these tests opens
a recorder. `ctest --test-dir <build-directory> --output-on-failure` runs them.

License: OpenAudioCopy code is GPL-3.0-only. nlohmann/json is MIT. libburn is
GPL-2.0-or-later. These notices are included in the wheel and application bundle.
