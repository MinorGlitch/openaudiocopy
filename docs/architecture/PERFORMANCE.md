# Audio performance

The portable arithmetic package is `native/audio-kernels`. It is a first-party
uv workspace member built with C++20, pybind11 and scikit-build-core. The app
requires its wheel. There is no slower fallback implementation.
Readable Python arithmetic in `openaudiocopy_kernels.reference` is available for
tests and explicit benchmark comparisons.

## Boundaries

The native module computes AccurateRip weighted sums, signed stereo peaks, gain
and fade arithmetic, and the CTDB repair arithmetic: syndrome planes, the
checksum window shifted to each read offset, error decoding and the read-offset
search. Track selection, missing coverage, matching, rereading and the vote
between reads remain in the Python core. So do the CTDB repair policy that
chooses probe lanes and hint sets, the limit on candidate offsets, the check
that offsets agree, and final CRC validation. Each call works on a bounded
audio block or a bounded batch of offsets and uses explicit little-endian
decoding and integer widths. It holds the immutable input bytes while it
releases the Python interpreter lock. CTDB state serializes updates and
snapshots internally. Cancellation stays at the existing reading checkpoints,
and the offset search checks it between batches of 256 offsets.

The original Python CTDB decoder is kept in `tests/support/oracles/ctdb_decoder.py`.
Tests compare the native decoder with it on random syndromes, erasures and
offset-search settings.

C2 decoding uses byte translation and zero-filled blocks.

CRC-32 and SHA-256 already use native library routines. Output readback, decoded
FLAC verification, freshness checks and independent acquisition counts remain
enabled.

Gain and fades run on at most 4,096 stereo frames between cancellation checks.
Signed division truncates toward zero. Overlapping fades round separately in
the original order. Gain clips only after scaling. Percentage thresholds, source
coverage, Test/Copy comparison and normalized-output reporting remain in Python.

## Virtual operation

The virtual drive generates audio per bounded read command. Fault injection and cached
responses still operate on individual sectors. Fast mode omits only simulated
bulk-transfer waits. Single-sector hit/miss timing remains enabled for drive
capability detection.

```sh
OPENAUDIOCOPY_VIRTUAL_FAST=1 uv run openaudiocopy --virtual-disc
```

In PowerShell, set `$env:OPENAUDIOCOPY_VIRTUAL_FAST = "1"` before launching.
The environment setting affects virtual workspaces only. This timing option
leaves frozen expected AccurateRip and CTDB data, cache contents, C2 warnings,
faults and media-change behavior unchanged.

## Repeating measurements

```sh
uv run python scripts/benchmark_audio.py
uv run python scripts/benchmark_audio.py --fast
uv run python scripts/benchmark_audio.py --fast --reference
```

The benchmark uses deterministic nonsilent PCM from the virtual album and
reports medians. It writes no output or library files. The combined measurement
includes secure acquisitions, C2 decoding, AccurateRip, CTDB accumulation and
CRC and SHA checksums. It excludes output publication, encoding, UI and final
database matching. Do not present it as a full extraction measurement.

Observed on the development Mac, Python 3.14, with 30 seconds of PCM and three
repetitions:

| Operation | Before | Optimized |
| --- | ---: | ---: |
| AccurateRip v1/v2 | 0.147 s | 0.0005 s |
| CTDB accumulation, 16 syndromes | 0.459 s | 0.022 s |

These are local measurements and guarantee nothing on other machines. Normal
virtual timing includes the simulated waits on purpose.

## Verification and builds

```sh
uv run pytest tests/core/test_audio_kernels.py tests/core/test_bulk_c2.py
uv run pytest tests/core/test_repair_kernels.py tests/core/test_peak_kernel.py
uv run pytest tests/demo/test_fast_reading.py
uv run python scripts/check_native.py
uv run python scripts/build_packages.py
uv run python scripts/check_package.py
```

Native arithmetic tests exhaust all 65,536 field values at all sixteen roots,
compare complete syndrome planes against the packed Python recurrence, and cover
AccurateRip overflow, chunking, invalid bounds, immutable inputs and concurrent
state access. Existing independent AccurateRip and CTDB fixtures exercise the
production pipeline and repair validation.
Repair-arithmetic comparisons cover arbitrary syndromes, known error
positions, and both boundary-shift directions. Peak tests exhaust all signed
16-bit values in both channels.

`check_native.py` checks formatting, builds every native package with warnings
as errors, runs its tests and clang-tidy, and runs every package's tests under
address and undefined-behavior sanitizers; see
[native code checks](../development/NATIVE_CODE.md). The Python binding tests
also exercise bad buffer geometry and lifetime restrictions. CI builds and runs
the application and wheel checks on macOS, Linux and Windows. Native sanitizer
checks run on all three; Windows has only the address sanitizer. Local checks cannot replace those platform runs.

Local validation on 2026-10-28 passed all 2,578 tests, the Ruff lint and format
checks, Pyrefly, the dependency-lock check and native ASan/UBSan checks. All
four workspace wheels built, and the clean installed-wheel extraction,
verification, repair and UI smoke check passed. Windows and Linux execution and
physical-drive throughput were not measured locally.

Healthy-disc processing should stay ahead of drive delivery. Rereading damaged
audio, maximum-compression encoding and slow output storage need separate
timings. Do not weaken their safeguards to improve a throughput number.

## Complete extraction

```sh
uv run python scripts/benchmark_extraction.py --fast --album horizons
uv run python scripts/benchmark_extraction.py --fast --album horizons --codec flac
uv run python scripts/benchmark_extraction.py --fast --codec flac --image --test-copy
uv run python scripts/benchmark_extraction.py --fast --codec flac --scenario damaged
```

The extraction benchmark uses the normal application service and temporary output
files. Its timer includes offline AccurateRip/CTDB lookup and matching, secure
reads, PCM checksums, peak measurement, WAV/FLAC output, tags/artwork, output
validation, CUE publication and logs. The damaged scenario also prepares, proves
and applies CTDB repair. Assertions require successful verification and
published outputs. Test & Copy must match. Workspace setup, layout discovery and
cleanup are outside the timer. `--profile` reports CPU work on the calling
thread. That profile leaves out subprocess and encoding-worker CPU, which still
counts in wall time.

Full-pipeline profiling found repeated signed peak scans on every output. The
compiled replacement took 0.00055 s for 30 seconds of PCM, against 0.0522 s for
the original scan, about 95 times faster. It keeps the handling of both
channels, short tails and the `-32768` magnitude. Normalization policy remains
in Python.

## Follow-up optimizations

Progress updates caused repeated disc geometry and verification-eligibility
checks. The immutable extraction plan now prepares eligibility and total work
once. Replacing its settings or selection recomputes those values. Media-change
checks still run during acquisition.

Encoder concurrency uses the existing worker setting.

```sh
uv run python scripts/benchmark_processing.py
uv run python scripts/benchmark_processing.py --reference
uv run python scripts/benchmark_extraction.py --fast --album horizons --normalize
uv run python scripts/benchmark_extraction.py --fast --album horizons --codec flac --workers 2
```

Paired measurements on three seconds of PCM, median of five trials:

| Processing | Scalar arithmetic | Native arithmetic |
| --- | ---: | ---: |
| Normalization gain | 0.027772 s | 0.000195 s |
| Overlapping fades | 0.034932 s | 0.000311 s |

The scalar path is benchmark-only. Differential tests retain the original
processing implementation and compare clipping, complete signed-word coverage,
buffer boundaries, very large positions and cancellation checkpoints.

A CTDB batching experiment improved the native update loop by only about 0.4%
at the ordinary three-block batch size. Larger batches improved about 4% in the
isolated calculation. The experiment was dropped, and the existing CTDB kernel
stays in use. No verification work was removed to obtain the speedups above.

Follow-up validation passed all 2,714 collected tests, native ASan/UBSan checks,
all four wheel builds and the clean installed-wheel smoke check on macOS. Ruff
passed for the changed performance files. Repository-wide lint and type checks
also reported findings in CUE and splitting files developed at the same time,
outside this performance change.

## Media checks and gap analysis

The next audit found work that the earlier virtual-disc profile did not show.
Physical adapters rediscovered devices and loaded the full TOC for every audio
acquisition. Stable configured reads now retain the TOC for the connection's
media generation. Live checks still run before and after every read. Each new
connection captures and checks its own TOC. Removal, reinsertion of the
same disc, device reconnection, malformed transfers and cancellation still abort
the acquisition. Cache-displacement reads retain their intermediate validation.

- macOS uses direct IOKit queries for the original active device and media IDs
  during reads. `ioreg` remains only in discovery/opening, outside the read loop.
  The configured read previously launched it six times and loaded three TOCs.
  Stable reads now launch no subprocesses and reread no TOC.
- Windows checks the selected present devnode and its arrival property through
  Configuration Manager, then checks the opened handle's media-change counter.
  It no longer enumerates every optical interface for each lifetime check.
- Linux retains the live drive status, timed media-change and disk-sequence
  checks. The configured read trace decreased from 25 explicit native calls to
  seven: six generation/status ioctls and one audio command, with no TOC command.
- The session normalizes target audio/C2 once. Acquisition no longer decodes the
  target and discards the result before the session decodes it again. The
  session publishes freshness only after its validation succeeds.

[Apple's entry-ID matching API](https://developer.apple.com/documentation/iokit/1514880-ioregistryentryidmatching),
[Microsoft's present-devnode lookup](https://learn.microsoft.com/en-us/windows/win32/api/cfgmgr32/nf-cfgmgr32-cm_locate_devnodew)
and [device property query](https://learn.microsoft.com/en-us/windows/win32/api/cfgmgr32/nf-cfgmgr32-cm_get_devnode_propertyw)
document the native query requirements. ABI checks cover the relevant native
widths and constants. Native boundary tests cover missing or replaced
identities, invalid property types and sizes, cancellation, and IOKit reference
ownership. A real macOS active-system-service query measured 5.2 microseconds
per lookup. `ioreg` had measured 11.2 milliseconds per invocation. These are API
timings taken without an optical drive. They do not measure ripping speed.

Gap-silence measurements use a portable C++ block kernel for exact stereo-zero
counts, signed peak magnitude and first/last sound positions. Python still owns
addresses, missing-sample coverage and read scheduling. Differential tests
cover every signed 16-bit sample in either channel, chunk boundaries, negative
addresses and unobserved padded samples.

Paired medians of five trials on the same local machine:

| Work | Scalar reference | Optimized |
| --- | ---: | ---: |
| Silence statistics over 30 seconds of nonsilent PCM | 147.521 ms | 1.853 ms |

```sh
uv run python scripts/benchmark_reading.py --reference
uv run python scripts/benchmark_reading.py
```

The same script times a 32-sector secure read with one C2-flagged frame, which
takes one rereading round. `--reference` replaces only the silence meter.

Validation passed the 2,881-test full suite, followed by focused tests for the
final native-query error handling. Repository-wide Ruff, formatting and Pyrefly
checks passed, as did native ASan/UBSan, the Darwin SDK ABI check, four wheel
builds and the clean installed-wheel extraction/verification/repair/UI smoke
test. Windows and Linux hardware runtime and physical-drive throughput remain
for hardware validation. Local adapter checks use emulated native responses.

## Editor display and playback responsiveness

These measurements were taken in October 2026 on macOS, with Qt's offscreen
platform for the GUI probes. They describe the measured workloads only. They
are not audio-device latency figures or universal timing guarantees.

At a 1120 × 600 canvas, the original full redraw took a median 23.7 ms and
occasionally 125.7 ms. Playback updates requested it every 10 ms. With cached
plots, axes and markers, a moving-playhead repaint takes a median 0.021 ms and
a maximum of 0.219 ms. A complete cached repaint takes 0.337 ms. A streamed
strip patch takes a median 0.296 ms and a maximum of 1.214 ms. Geometry changes
still prepare
new plot images, about 19.9 ms in this case, but normal repaint events do not.

An actual editor-window probe ran gain and equalization on a four-minute
snapshot while playing audio, selecting ranges and changing frequency scale.
A 5 ms GUI timer had these gaps:

| Workload | 99th percentile | Maximum |
| --- | ---: | ---: |
| Initial streamed view | 9.2 ms | 9.4 ms |
| Gain with playback/navigation | 21.1 ms | 58.2 ms |
| EQ with playback/navigation | 8.2 ms | 52.4 ms |

The clocked test output recorded no buffer starvation. A separate muted macOS
Qt-output probe ran through eight 150 ms GUI stalls with no observed output
errors. Both the previous buffer and the larger requested buffer passed that
native probe, so the probe does not show that buffer size alone causes audible
crackling. Playback
refill is independent of GUI callbacks, and position delivery retains only the
latest output clock reading.

Find-pops profiling identified millions of Python sample lookups and windowing
operations as the main cost. Moving that fixed-size calculation into the existing
native audio package preserves the Python candidate-search rules and releases the
GIL during computation. A three-minute synthetic stereo tone scan changed from
7.853 s to 0.245 s. A 10 ms GUI timer's maximum gap changed from 707 ms to
11.1 ms.
The new worker scanned a 54-minute synthetic album in 4.369 s with a maximum
11.03 ms timer gap. These worker-only probes exclude drawing and progress updates.
The 12-second editor example returned the same 130 candidate regions before and
after the change.

Regression checks are in `tests/editor/test_pop_analysis.py`,
`tests/editor/test_canvas.py`, `tests/editor/test_streaming_view.py`,
`tests/editor/test_streaming_verifier.py`, `tests/playback/test_output_timing.py`
and `tests/playback/test_latency_verifier.py`. They compare streamed and complete
pixels, scalar and native pop results, cancellation, late results, GUI stalls,
coarse playback counters and exact PCM continuity through pause/resume.

A subsequent close-zoom probe found that resetting interpolation on every native
counter increment still produced uneven cursor motion. With a muted macOS output,
successive position changes varied from 0.396× to 1.205× real-time speed. A
continuous display clock with bounded rate correction reduced this to 0.992×
to 1.007× in the repeated probe. This measures cursor motion against elapsed
time. It does not measure speaker latency.
`tests/playback/test_clock_motion.py` covers block counters, uneven polling,
clock drift and starvation. The editor timing test checks that service
notifications cannot interleave a second animation cadence.

## Cache windows

The session reads a clearing window only when its read history requires one.
See [cache reading](../drives/CACHE_READING.md#when-a-read-needs-clearing). On the
virtual drive with a 16-sector cache and a 32-sector displacement rule, a
two-read secure copy of the six-track test album (6,525 sectors) issues 666
audio commands for 14,388 sectors and 6 clearing commands for 192 sectors.
Clearing before each of those audio commands would have read 21,312 sectors.
These are command counts from the simulator. They are not drive timings.

Cache planning has one session owner, `CachePlanner`. It stores bounded failed
transfers and merged readable coverage from complete clearing sequences. A
failure removes only the affected coverage. Before reducing packet sizes, the
planner considers known readable alternatives near failed clearing areas. It
returns to the nearest windows outside those areas unless completed command
timings favor another known area. Extraction reads, detection and probing use
the same geometry implementation. There is no single-last-window fallback.

A frozen trace containing 553 plans reproduced the remaining issue in the
previous implementation. In that trace, 28 plans used smaller packets even
though older successful readable areas remained eligible. Replaying the actual
recorded completion and failure events through the new planner keeps all 28 at
eight 64-sector commands. That includes the worst previous plan of 128
four-sector commands. Total planned commands fall from 5480 to 4424 for those
same 553 targets. These are counterfactual geometry comparisons built from real
prior observations. No drive ran these commands, and no physical elapsed time
was measured. Every alternative still requires full rereading and validation.

Tests cover overlapping history that previously crowded out older alternatives,
both nearest windows failing, bounded history and genuine transfer limits, current
mixed-mode/target/read-ahead geometry, FIFO/LRU partial residency, media
changes and cancellation. The ordinary virtual workspace also exercises healthy
target audio between recurring failing areas, with older readable clearing coverage.
Diagnostics expose `known_readable_window`, the complete planned window and its
command count. Whether a target still fails, and what clearing the cache
really costs, show only when a drive runs the commands.

Cache selection also retains bounded command costs by audio region. Successful
slow reads can move later clearing to a faster measured window without reducing
the eviction extent or transfer size. Cost candidates come from retained timing
boundaries. An unknown region never gets a favorable cost. Timing only hints at
a location, and the planner resets it when the speed changes.
[Cache reading](../drives/CACHE_READING.md) describes the cost estimate and its
limitations. The virtual slow-region test checks exact PCM and fresh
acquisitions after relocation.

Validated acquisition diagnostics report `acquisition_seconds`, acquisition ID,
freshness and `c2_marked_frames`. When C2 data is missing, `c2_marked_frames` is
null. The time of a read
that needed a clearing window includes that window. Only validated responses emit
this event. These measurements do not select audio or change how often a block is
reread.
