# Spectrogram and waveform analysis

OpenAudioCopy uses the existing native-kernel package for a small double-precision
KISS FFT build. It does not require a SoX executable, NumPy, SciPy, PyQtGraph or a
second audio decoder. Qt renders RGB data from the portable analysis code.

## Source references

- [SoX spectrogram implementation, pinned source](https://github.com/chirlu/sox/blob/42b3557e13e0fe01a83465b672d89faddbe65f49/src/spectrogram.c)
  supplies the reference for the default dark palette, separate channel panels,
  Hann window and 120 dB display range. The palette curve follows
  `make_palette`, copyright 2008–2009 robs@users.sourceforge.net,
  LGPL-2.1-or-later. SoX's [manual](https://github.com/chirlu/sox/blob/42b3557e13e0fe01a83465b672d89faddbe65f49/sox.1)
  documents its spectrogram options. OAC's surrounding implementation is original.
- [KISS FFT 131.1.0](https://github.com/mborgerding/kissfft/tree/8f47a67f595a6641c566087bf5277034be64f24d)
  supplies the FFT, under BSD-3-Clause. Only the 1-D complex and real transforms
  and required headers are compiled. `native/audio-kernels/vendor/kissfft` is a
  Git submodule at that commit, unchanged.
  Its copyright and license ship in the native wheel. This is compiled into the
  existing extension; there is no extra shared-library loader or executable.

## Source and result contracts

`core.spectral.AudioSamples` is a read-only protocol:

```python
@property
def frames(self) -> int: ...
def read(self, start: int, count: int, cancel: CancellationToken) -> bytes: ...
```

It describes stereo 44,100 Hz signed 16-bit little-endian PCM. Reads must return
exactly `count * 4` bytes. A short read fails analysis; it does not turn into
silence. An immutable editor document, decoded audio file or ordinary virtual
source can implement the same interface. No optical drive is required.

`SpectralSettings` selects a periodic Hann window and an integer sample hop.
Its default is 2048 frames / 512 frames. Presets are:

| Preset | Window / hop | Frequency spacing | Window duration |
| --- | --- | --- | --- |
| `TRANSIENT` | 512 / 128 | 86.13 Hz | 11.61 ms |
| `BALANCED` | 2048 / 512 | 21.53 Hz | 46.44 ms |
| `FREQUENCY` | 8192 / 2048 | 5.38 Hz | 185.76 ms |

Other power-of-two windows from 256 to 16,384 are supported. Hop cannot exceed
half the window length. This overlap keeps every sample covered by centered
windows, including audio after the final center near the document's end.

```python
analyze_tile(source, settings, first_column, columns, cancel) -> SpectralTile
analyze_overview(
    source, settings, first_frame, frames, columns, cancel, progress=None
) -> SpectralOverview
analyze_peaks(
    source, first_frame, frames, columns, cancel, progress=None
) -> PeakEnvelope
```

A detailed window's absolute center is `column * hop_frames`. Its interval is
`[center - window_frames // 2, center + window_frames // 2)`. Only portions before
frame zero or after the document end receive zero padding. A tile or read-batch
boundary does not change window placement, normalization or samples.

Both spectral records carry two immutable `bytes` arrays: left and right.
Each contains little-endian float32 dBFS values in **column-major order**, with
`bins = window_frames // 2 + 1` consecutive values per column. Bin `k` represents
`k * 44100 / window_frames` Hz, including DC and Nyquist. `value(channel, column,
bin_index)` provides endian-safe individual access. Tile `center_frame()` and
overview `window_range()` expose exact coordinates; no floating-point time
accumulation determines sample positions.

An overview includes fixed-grid windows whose centered time cells intersect the
requested view. The first or last center may be just outside the view; the last
available cell covers the document tail. It groups those consecutive windows
into at most 2048 display columns. `frame_range(column)` gives each pixel's exact
time-cell edges, clipped to the view. Groups can differ by one window, so a
renderer needing exact placement uses these edges rather than uniformly
stretching the whole image. Each result is the **arithmetic mean
of linear bin power**, then converted to dB. It is not an average of dB values,
peak normalization or a sample of widely separated windows. A narrow transient
can be quieter in a long overview; the waveform envelope retains the exact
minimum and maximum in every display interval. Zoom requests detailed tiles.

`PeakEnvelope.frame_range(column)` returns each half-open sample interval. Its
left/right fields are immutable tuples of signed-16 `(minimum, maximum)` pairs.
Every sample contributes, including brief peaks and the final partial interval.

## Streaming views

Interactive views use the same calculations through incremental iterators:

```python
iter_overview(
    source, settings, first_frame, frames, columns, cancel,
    *, strip_columns=32, progress=None,
) -> Iterator[SpectralStrip]
iter_peaks(
    source, first_frame, frames, columns, cancel,
    *, strip_columns=32, progress=None,
) -> Iterator[PeakStrip]
```

A request's complete column layout is calculated once. Each iterator yields
consecutive immutable strips as they finish; it does not first build the whole
view. A strip contains 1–256 display columns, with 32 as the default. The final
strip may be shorter. Requests are validated before iteration; source reads
begin only when the iterator is advanced. It does not create background tasks
or own the source's lifetime.

`SpectralStrip` exposes `settings`, `first_display_column`,
`total_display_columns`, `columns`, `channels`, `frame_ranges` and `averaged`.
Channel bytes and numeric access follow the complete spectrum contract.
`frame_range(local_column)` gives the exact requested-view coordinates for that
column. `averaged` describes the entire requested view: it is true when at least
one output column combines multiple FFT windows. The strip implements `Spectrum`
and can be passed directly to `rasterize()`.

`PeakStrip` exposes the whole request's `first_frame`, `frames` and
`total_columns`, plus its own `first_column`, `columns`, `left` and `right`.
Its `frame_range(local_column)` accounts for the global column offset. Source
intervals therefore remain identical when a different strip size is chosen.

The existing `analyze_overview()` and `analyze_peaks()` APIs collect the same
underlying streams. Joining all strips reproduces their channel data exactly,
including uneven groups, partial-hop view edges and the document tail.
Strip size changes delivery granularity only; it does not change FFT placement,
power averaging, source reads, peak coverage, levels or frequency mapping.

Rendering code can place each strip into an existing image using its global
column offset and frame ranges, leaving earlier data visible. Axes, labels,
legends and selection overlays do not belong to the strip and need not be rebuilt
when more audio arrives. Workers may throttle delivery to the UI without changing
the numerical work. Cancellation is checked between bounded batches and when
iteration resumes after a yield. Already delivered strips remain valid, but a
cancelled or failed stream is not a completed analysis.

## Levels and rendering

PCM is divided by 32768. FFT magnitudes are divided by the Hann coefficient sum.
Interior positive-frequency bins are doubled to include their negative-frequency
partners; DC and Nyquist are not doubled. A bin-centered sine with peak amplitude
0.5 therefore reads -6.0206 dBFS. Spectral silence is stored as -200 dBFS. Levels
remain absolute when the visible area, tile size or neighbouring audio changes.

```python
rasterize(
    spectrum,
    channel_height,
    frequency_scale="linear",  # keyword-only; "log" and "mel" also supported
    minimum_hz=20.0,
    floor_db=-120.0,
    ceiling_db=0.0,
    cancel=None,
) -> SpectralImage
```

`SpectralImage` contains `width`, `height`, `stride` and packed `rgb` bytes for
Qt's RGB888 image format. The left channel occupies the top `channel_height`
rows, and the right channel follows directly. High frequencies are at the top
of each panel. `frequency_at_row()` supplies the axis mapping within a panel.
Log mode excludes the DC bin; its default lower axis limit is 20 Hz. The
frequency resolution remains limited by the selected FFT window.

Mel mode includes DC and uses the HTK mapping
`mel = 2595 * log10(1 + Hz / 700)`, documented in the
[librosa frequency conversion reference](https://librosa.org/doc/main/api/generated/librosa.mel_frequencies.html).
It changes the vertical display coordinates, not the FFT or its dBFS values.
Pixels and Hz axis labels share the same conversion. Streaming strips, cached
views, PNG exports and clipboard images all use that mapping. No new library or
Mel filter-bank processing is required.

When several bins occupy one vertical pixel, rendering uses their highest level
to keep narrow tones visible. This display reduction does not alter numeric
results. Qt owns axes, channel labels, selection, transport position and the dB
legend. `sox_palette()` returns the 251 RGB entries used by SoX's default dark
palette. Rendering uses a fixed level range, not per-tile colour normalization.

This is **SoX-style rendering**, not a promise of identical SoX PNGs. SoX chooses
its transform/averaging intervals from output geometry and modifies windows at
file edges. OAC uses the fixed document grid and unchanged Hann windows described
above. OAC correctly applies single-sided DC/Nyquist scaling; SoX's implementation
uses its common factor at those bins. Pixel coordinates, edge brightness and
frequency resampling can therefore differ even with the same palette.

## Bounds, cancellation and FFT reuse

Detailed tiles contain at most 256 columns. Analysis reads no more than 65,536
stereo frames at once and performs at most 32 transforms between cancellation
checks, fewer for large windows. Streaming overviews scan bounded batches and retain only
the current column's accumulated power and current strip. Complete APIs also
retain their final display data. Neither
spectral nor peak analysis allocates a full album. Progress receives
`(completed_frames, total_frames)`; cancelling in the final progress callback is
honoured before a result is returned.

The native `RealFFT(size)` primitive supports powers of two from 8 to 65,536.
`forward(samples)` accepts a sequence of finite real numbers and returns the
unnormalized positive complex spectrum, length `size // 2 + 1`.
`inverse(spectrum)` returns `size` real values normalized by `1 / size`.
DC/Nyquist must have zero imaginary parts. Plans are reused and protected against
concurrent calls; the GIL is released during calculation. Audio editing owns
window/overlap processing, gains, clipping and output publication.

## Validation and measured cost

Tests compare native transforms with an independent direct DFT, analytic
impulse/DC/Nyquist/tone results and inverse reconstruction. Other checks cover
separate channels, amplitude scaling, document-edge padding, tile and batch
boundaries, power averaging, signed peaks, short-read errors, cancellation and
RGB/frequency coordinates. Streaming checks compare joined numeric bytes, source
read intervals, frame coordinates and RGB images across strip sizes; they also
check early delivery on a generated full album and cancellation before and after
yields. The optional installed-SoX test confirms all 251
palette entries and a bin-centered half-scale sine's displayed level. SoX is not
needed to run the other tests or the application.

A local Apple Silicon run on 2026-10-29 measured the following using generated
PCM, a 2048/512 window/hop and no disk or decoder cost:

| Operation | Elapsed |
| --- | ---: |
| 256 detailed spectral columns | 0.007 s |
| 54-minute stereo overview, 1024 columns | 3.018 s |
| Overview RGB rendering, 256 rows per channel | 0.146 s |
| 54-minute waveform envelope, 1024 columns | 0.161 s |

The combined benchmark process peaked at 54.6 MB RSS, with a largest source read
of 65,536 frames. These are local measurements, not runtime guarantees. Run
`uv run python tests/spectral/benchmark.py` to repeat the bounded synthetic scan.
Source decoding and working-file IO add their own cost. Interactive scheduling
and caching belong to the editor service; this module does not start workers or
retain hidden global audio caches.
