# Audio editing and spectral inspection

Open **Tools → Process WAV**. The editor opens WAV, FLAC, MP3, ALAC and Opus through the
shared file readers; editable audio currently uses the application's stereo,
16-bit, 44.1 kHz format. It saves WAV, FLAC or ALAC. Opening a mono/stereo WAV or
FLAC with a different sample rate or bit depth offers **Convert to CD quality**
or **Cancel**. Nothing is converted until the user accepts. Other unsupported
formats fail before editing. **File → Open example audio** supplies a twelve-second offline
example with separate-channel tones, a frequency sweep, noise, clicks, DC offset
and silence. Extracted virtual albums also open through the normal file path.

Import conversion accepts integer PCM at 8–384 kHz with 8-, 16-, 24- or 32-bit
samples. It runs in the editor worker and streams the complete source through
64-bit floating-point buffers. SoXR's VHQ mode resamples to 44.1 kHz; sources
already at 44.1 kHz skip resampling. After resampling or when reducing a bit depth
above 16 bits, conversion adds unshaped TPDF dither before rounding to signed
16-bit samples. The dither is the difference of two independent uniform random
values, giving two output LSBs peak-to-peak, with no noise shaping. Mono is
duplicated into stereo without changing its level. Conversion does not apply
normalization, dynamic-range compression or ReplayGain adjustment.

**Clipping limitation:** resampling can produce peaks outside the signed 16-bit
range. Final quantization clamps values to −32,768 through 32,767. The conversion
reports a warning when samples exceed that range before dither is added; this
count does not include excursions introduced by dither. It does not reserve
headroom, reduce gain automatically or stop before accepting a clipped working
copy. The warning does not prevent clipping or restore lost peaks.

FLAC's full-stream MD5 and declared length checks remain active. The source is
unchanged on success, failure or cancellation. The converted document starts
unsaved and requires a different output filename, including when the chosen path
is an alias of the original.
Repeated tags and artwork survive; stale ReplayGain values are removed, and
pre-emphasis interval positions are scaled to the new sample rate.

The offline conversion fixture is `demo.editor.write_import_example(path, token)`.
It writes a two-second 96 kHz/24-bit stereo WAV without replacing an existing
file. Open that file through **File → Open** to test the same confirmation and
worker path used for ordinary files. The integration and frozen-package checks
use this fixture without hardware or network access.

The same Open example audio command covers the extended editor tools: copy a
passage for Paste Mix or Find & Replace, select the click at two seconds for
Smooth Selection or Replace Frequencies, and use Select/Play Peak Range to locate
it. The first second provides a noise-only profile. Delay effects work on any
selected passage. These use the normal document and processing services, with
no separate demo algorithms.

Process Audio opens as a separate non-modal window. The main window remains
usable during editing, analysis and file playback. Reopening the command brings
the existing editor forward. Its playback instance uses the ordinary audio engine
independently of disc playback; volume follows the shared application setting.
Closing the app asks about unsaved audio and waits for editor workers and playback
to stop before releasing their files.

A requested repair interval stays attached to the file being opened. Import
conversion validates that interval against the source length and rescales its
sample positions when the rate changes. An invalid or empty interval never
becomes whole-file repair. Failing, cancelling or declining an open, or choosing
another file, clears the pending automatic repair.

## Working with audio

- Drag over either plot to select stereo samples. Start/end controls set exact
  half-open sample positions. Scroll to zoom, use the horizontal bar to pan, or
  choose Show selection / Show all.
- Waveform, Spectrogram and Both share selection, zoom and playback positions.
  Spectrograms use SoX's default palette, separate channels, labelled time and
  frequency axes, and a fixed 0 to −120 dBFS scale. Linear, logarithmic and Mel
  frequency views and three resolution presets are available. Export spectrogram
  writes the visible interval as PNG with axes and analysis settings.
  **File → Copy view to clipboard** copies the current Waveform, Spectrogram or
  Both view as an image, with axes, selection and markers. It uses the same
  background renderer as PNG export; no file is created. The shortcut is
  Ctrl+Shift+C, or Command+Shift+C on macOS.
- Cut, copy, paste, delete and insert silence operate on whole stereo frames.
  Gain, normalization, fades, DC correction, equalization, reverse, channel
  operations, interpolation, glitch repair and noise reduction can process both
  channels or one selected channel. Smooth Selection, Echo, Reverb, Phaser and
  Flanger use unchanged source samples and keep the selected length. Replace
  Frequencies rebuilds a short damaged passage from nearby waveforms; it
  requires surrounding audio and accepts at most 2,032 frames.
  An empty selection means the whole document
  for processing; clipboard and selection export require an actual selection.
- Paste Mix combines selected audio with the clipboard, with separate starting
  and ending levels. At an empty cursor it uses the clipboard length, clipped
  to the document end. A nonempty selection must fit in the clipboard. Find &
  Replace searches near the selection for the closest clipboard match and
  previews an equal-length overwrite. Ties and approximate matches remain visible;
  neither command applies automatically.
- Select Peak Range selects eight samples around the largest sample peak;
  Play Peak Range auditions one second on either side through the normal transport.
  The peak is marked on the canvas. Silence has no peak.
- Processing first creates a preview. Hear original and Play selection compare
  the unchanged and processed audio. Apply adds one undo step; Discard leaves
  the current document unchanged. Pop detection only proposes positions to
  inspect and listen to. It does not assert that a transient is damage.
- Capture a noise profile from a selected noise-only passage of at least 4096
  samples, then choose Noise reduction on the audio to process. Profiles are
  per-channel and retain their FFT/window definition. File can save/load native
  `.oacnoise` profiles and import EAC `.nrp` profiles. A Noise Reduction preview
  enables Listen to Removed Noise and Export Removed Noise in Process Selection.
  Those commands use the original-minus-preview samples from the processed
  interval; unprocessed channels are silent. Export uses the checked audio writer
  and does not mark the document saved or replace its source.
- Save replaces the current supported file only after output validation. Save as
  chooses a new file; Export selection saves just that interval without changing
  the document's saved state. FLAC retains repeated tags and artwork. WAV's
  existing writer does not retain metadata; the editor warns before losing it.

File comparison opens linked read-only plots through **Inspect audio**. When an
offset is known, selections and view changes use it; each time axis still shows
that file's absolute positions. A view stops at its file boundary. Inspection
does not alter the comparison result or claim unmatched edges are equal.
**Possible Errors → Inspect audio** opens saved extraction audio at the selected
region, read-only. Neither path issues optical commands or changes extraction
logs, Test/Copy results or repair records.

## Responsibilities and lifetime

`core.editor` owns immutable audio pieces and portable DSP. A snapshot describes
unchanged source intervals or silence. Editing splices those pieces; undo and
clipboard reuse their samples. No Qt objects or encoder processes enter the core.
The processing algorithms, and where they deliberately differ from EAC's
results, are in [EDITOR_REFERENCE.md](EDITOR_REFERENCE.md).

Clipboard mixing combines the source emphasis states. A mix of ordinary and
emphasized audio is marked conflicting; an unknown input remains unknown.
Delay and smoothing effects retain uncertainty only where contributing samples
cross incompatible states. Waveform replacement requires one consistent state
through its source context; use a corrected copy for mixed-emphasis material.
Applying any edit removes obsolete ReplayGain tags.
The extended-operation references are [EDITOR_EXTENDED_EFFECTS.md](EDITOR_EXTENDED_EFFECTS.md),
[EDITOR_SEARCH_MIX.md](EDITOR_SEARCH_MIX.md) and
[EDITOR_NOISE_TOOLS.md](EDITOR_NOISE_TOOLS.md).

`application.editor` owns decoding, temporary PCM, history and saving. Input is
decoded once into an append-only private PCM file. Snapshots refer only to
completed intervals. Cancelled or short writes truncate the unfinished append
and cannot publish an edit. Previews carry their input snapshot; applying a
preview after another edit is rejected. Undo/redo restores snapshots exactly.
Saved state is tracked by snapshot identity, including undo back to the saved
version. Saving a selection does not mark the whole document saved.

History retains at most 100 operations. Each working PCM file is limited to
8 GiB; operations fail before exceeding that limit. Audio is read in bounded
blocks. Completed preview samples remain in working storage until their owner is
released; saving and reopening releases history. Closing a document releases its
storage once playback, analysis and clipboard stop referring to it. Replacing the
clipboard releases its previous audio. There is no permanent revision archive.

Saving reuses the existing codec adapters, metadata preparation, decoded-PCM
checks and rollback-capable replacement. Working output is beside its destination
so replacement stays on one filesystem. The original input hash prevents an
editor from overwriting a source changed by another program. Failed encoding,
validation or cancellation leaves the original in place. A failed rollback keeps
its recovery folder and reports its location instead of deleting the original.
Once replacement succeeds, the document adopts the saved hash even if temporary
folder cleanup fails. Cleanup is reported separately; a save-before-close stays
open to show that warning, with the document already marked saved.
Editor sessions are not persisted for recovery after an application crash.

`core.spectral` owns FFT analysis and RGB rendering. `ui.editor` owns controls,
plot painting, worker scheduling and shared playback. Analysis uses immutable
snapshots, an absolute sample grid, cancellable bounded batches and a cache of
four display results. Waveform and spectrum analysis deliver completed strips
through a queue limited to eight strips. The UI consumes a bounded batch every
16 ms. A newer view request cancels old work and rejects stale strips. Previously
drawn audio stays visible at its sample positions while new strips replace it.
Opening a different document clears the old view.

Finding pops adds channel-specific markers without changing the selection or
zoom. The result list formats visible entries on demand. Choosing a result is an
explicit navigation action. Manual selection, zooming or panning turns off
**Follow playback**, so playback cannot pull the view away while inspecting a
short region; the button turns following back on. Pending effect previews,
captured noise-profile ranges and comparison/inspection regions use the same
marker overlay. Edits invalidate marks whose sample positions are no longer
current. Mark labels are available on hover, and dense results merge visually at
the display's pixel resolution.

Plot pixels and axes/legends have separate image caches. Selection and playback
repaints only draw those cached images and the overlays; moving the playhead
invalidates its old and new narrow rectangles. Axes are prepared again only when
geometry, scale, labels or font change. The playhead samples the output's latest
consumed-audio clock on Qt window refresh requests, immediately before painting
its changed rectangles. It uses display synchronization where Qt supports it,
with Qt's update scheduling on other platforms. A separate fixed-rate timer no
longer drives cursor drawing. Follow playback keeps page boundaries anchored to
the visible interval, including when a delayed refresh skips a page. Playback
refill runs independently of the GUI; see [PLAYBACK.md](PLAYBACK.md).

File decoding, effects, analysis, encoding and PNG rendering/writing run in
workers. Operation progress keeps only the latest value and updates widgets at
most ten times per second. PNG export receives an immutable render snapshot,
not a widget. Closing cancels work and waits for worker and playback cleanup.

The user's later preference for a small SoX-style implementation supersedes the
initial SciPy/PyQtGraph proposal. The existing native package now includes the
small KISS FFT implementation. Spectral rendering requires no NumPy, SciPy,
PyQtGraph or SoX runtime. Explicit import conversion separately uses python-soxr
and NumPy; it does not add a SoX or FFmpeg executable. Numerical conventions,
upstream attribution, packaging and measured
full-album performance are in [SPECTROGRAM.md](SPECTROGRAM.md).

## Validation

Tests cover exact splices/history, clipboard source lifetime, cancelled/short
edits, stale previews, storage limits, original-file changes, WAV/FLAC saves and
repeated tags; known effect equations and channel/boundary/chunk behavior;
spectral tones, silence, tiled/overview coordinates, levels and cancellation;
Qt selection, preview/undo/save, linked inspection, PNG export and offline
example processing; streamed/full pixel equivalence, stale-strip rejection,
bounded delivery, cached repainting and playback during GUI stalls. The virtual recovery-results test exercises the actual
Possible Errors → Inspect audio path and nested-window return.

Physical drive validation remains separate. Freehand spectral painting,
recording, native high-resolution editing and multichannel downmixing remain
outside this milestone.

## Editor controls

The footer has three aligned groups: playback, selection fields, and a vertical
volume fader with vertical L/R output meters. Labels, inputs and action rows have
separate spacing. One
play/pause button handles playback and resume; stop, start/end navigation, a time
readout and Follow playback sit beside it. Space toggles playback when the key
is not being used by an input control. Preview actions and pop navigation appear
only when relevant. Status and progress share the existing length/action row;
there is no separate message area beneath the controls. Long messages are
shortened on screen, with their full text available through Details or the
tooltip. Messages and preview actions do not change the canvas height.

The canvas uses its full height apart from tick labels and the color scale. The
view selector names the display mode; it is not repeated above the plots. Time
units appear beside the final tick instead of in a separate caption row.

The view toolbar independently selects waveform/spectrogram and Stereo/Left/Right.
Visible channels affect canvas panes and copied/exported images; they do not
change edit targets or auditioned audio. Switching channels reuses prepared plot
data. Zoom offers a logarithmic slider, step buttons, fit-all and fit-selection;
wheel zoom stays anchored to the pointer, and horizontal/Shift scrolling pans.
Rapid slider changes are coalesced before requesting display analysis. The same
controls work with the offline example and virtual-disc output files.
