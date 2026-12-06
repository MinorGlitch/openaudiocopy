# Noise profiles and removed-noise audio

Noise profile files belong to `application/editor/noise_profiles.py`. Noise
reduction continues to use `core/editor/filters.py`; loading a profile does not
introduce another filtering implementation. The editor runs file operations,
profile capture, preview rendering and removed-noise preparation in background
tasks.

## Native profile files

`.oacnoise` is UTF-8 JSON with format `openaudiocopy-noise-profile`, version 1.
It stores these fields:

| Field | Value |
| --- | --- |
| `format` | `openaudiocopy-noise-profile` |
| `version` | `1` |
| `sample_rate` | `44100` |
| `window_frames` | `4096` |
| `window` | `hann-symmetric` |
| `scale` | `normalized-pcm-magnitude` |
| `left`, `right` | 2,049 magnitudes each, from DC through Nyquist |

Magnitudes use the unnormalized FFT of windowed PCM divided by 32,768.
They must be finite numbers between zero and 4,096. Boolean values are invalid.
Files larger than 256 KiB, duplicate or unknown fields, incompatible audio
settings and incorrect bin counts are rejected before installing the profile.
The current filter supports only these rate and window settings. A profile is
not resampled to fit a different transform.

`load_noise_profile(path, cancel)` returns a validated `NoiseProfile`.
`save_noise_profile(profile, path, cancel)` writes a temporary file in the
destination directory, flushes it and replaces the destination atomically.
Cancellation before replacement preserves an existing profile. Once replacement
succeeds, saving has succeeded. Profiles are small and bounded; callers display
the operation state rather than an artificial percentage.

## EAC profile import

EAC saves noise profiles with the `.nrp` extension. A profile file is exactly
131,072 bytes: two channel regions of 65,536 bytes each. Each channel starts
with 4,096 little-endian binary64 magnitudes, followed by 4,096 doubles that
carry no profile data.

The importer validates every meaningful magnitude and takes bins 0 through
2,048 for OAC's real FFT. It ignores each region's tail, whose contents are
arbitrary. The file must have its exact expected length. The magnitudes are on
the same scale as OAC's, an FFT of PCM divided by 32,768, so they need no unit
conversion.

This is read-only format support. OAC saves `.oacnoise` files and rejects saving
JSON under a `.nrp` extension. Imported spectra retain their values, but OAC's
floating-point filter does not promise output identical to EAC's. The importer
rejects malformed values, such as nonfinite or negative magnitudes.

## Removed-noise preview and export

`core/editor/noise.py` computes the difference between the original PCM and
the already rendered preview. It never reruns the noise filter. Both snapshots
use the same document coordinates and total frame count.

For each selected channel and frame:

```text
removed = clamp(original - processed, -32768, 32767)
```

The processed PCM has already been rounded and clipped by the ordinary filter.
Subtraction is integer-exact until the final saturation. Unselected channels
contain zero, and the output contains exactly the selected number of stereo
frames. Reads are bounded and cancellation is checked between blocks.

`prepare_removed_noise` appends this stream to the existing temporary PCM store.
The resulting immutable `AudioSnapshot` feeds ordinary playback or `save_audio`.
`positioned_noise` surrounds it with unstored silence so audition keeps the
playhead in document coordinates. Export uses only the selection-length
snapshot and the ordinary checked WAV writer. Appending later edits does not
change the prepared audio. A cancelled append rolls back its temporary storage;
a cancelled save does not publish a partial WAV.

EAC's noise reduction also writes the removed noise to an auxiliary
`.Noise.wav`. OAC's removed-noise audio is the same selected-channel difference
with final clipping. Unselected channels are silent, and a cancelled export
leaves no partial file.

## Verification and virtual workspace

`tests/editor/test_noise_profiles.py` checks native round trips, the independent
raw `.nrp` layout, ignored region tails, malformed inputs, file size limits,
atomic publication and cancellation. `tests/editor/test_removed_noise.py` checks
selection boundaries, channel masks, saturation, chunk-size independence,
storage rollback and PCM read back from the ordinary WAV exporter.

The virtual editor example's opening second contains generated noise. The
integration test captures a profile there, saves and reloads it, prepares a
reduction preview, prepares the removed audio, positions it for audition and
exports it through the same services used by real files. It needs neither a
drive nor a network service.
