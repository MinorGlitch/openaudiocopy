# ReplayGain

Tools → ReplayGain scans saved WAV, FLAC, MP3, ALAC and Opus files. Select
**Treat these files as one album** explicitly when their relative loudness
should be preserved. Review the measurements, then write or remove tags. The
scan measures WAV files but does not write ReplayGain tags to them. Scanning
never changes audio. The scan window leaves the main window available and
remains open if the inserted disc changes.

Output Presets has an independent ReplayGain choice for each FLAC, MP3, ALAC or
Opus preset: Off, Scan each track, or Scan selected files as one album. The
selected files in that extraction, conversion or CUE-splitting job form the
album. Different output presets have separate measurements, including decoded
MP3. The preset must have tags enabled.

Playback Options and the audio editor offer Off, Track and Album modes. Off is
the default. Album mode uses album tags; missing or malformed tags leave gain
unchanged. The volume slider remains independent. Playback changes never enter
saved audio, extraction CRCs, or encoder input.

## Calculation

- ReplayGain 2: BS.1770 K-weighting, stereo 44.1 kHz PCM, 400 ms blocks at 100 ms
  intervals, −70 LUFS absolute gate, then a relative gate 10 LU below the mean of
  the absolute-gated blocks. Gain is −18 LUFS minus integrated loudness.
- `libebur128` 1.2.6 supplies the weighting filter and block measurements. Its
  unmodified C source is the Git submodule `native/audio-kernels/vendor/libebur128`
  at the v1.2.6 commit, and the kernel package bundles its licenses. Users need
  no other library or executable installed.
- Analysis keeps exact double-precision block energies as packed bytes. There
  is no loudness-bin rounding, so rounded intermediate values cannot move a
  quiet passage near the relative gate in or out of the measurement.
- Each track starts its own filter and block windows. Album analysis combines
  all its member blocks and applies the album gate once. It does not average
  track gain values or create cross-track blocks.
- Peak tags store the greatest absolute decoded sample divided by 32768.
  Playback limits gain against that sample peak; it has no true-peak limiter.
  Without a valid peak, playback applies no positive gain.
- Silence, audio below the absolute gate, and files shorter than 400 ms have no
  measurable integrated loudness. Their actual peak remains available, and the
  scan does not invent a track gain. They can still belong to an otherwise
  measurable album.
- `REPLAYGAIN_TRACK_GAIN`, `REPLAYGAIN_TRACK_PEAK`, `REPLAYGAIN_ALBUM_GAIN` and
  `REPLAYGAIN_ALBUM_PEAK` use standard FLAC comments or MP3 TXXX fields. New scans
  replace old ReplayGain/R128 fields. Gain is stored to two decimal places;
  peaks use eight decimal places. The scan stores the measured gain without a
  clipping adjustment; the player prevents clipping.

The audio-file reader restricts file work to stereo 44.1 kHz, 16-bit decoded
audio. Both decoding and native filtering run off the UI thread. Analysis holds
a small PCM buffer and eight bytes per accepted loudness block, about 24 KiB for
a five-minute track. A scan or selected batch may retain at most 128 MiB of
block measurements. The limit covers measurements only; it does not bound
total process memory.

## Ownership and restart

`core/loudness` owns measurements, album calculation and tag/playback policies.
`audiofiles/loudness` streams final decoded files. The application service groups
user-selected files and uses the normal reviewed tag writer. That writer checks
that compressed audio bytes are unchanged and preserves unrelated metadata.

The scan caches completed standalone results by full-file SHA-256. Cancelled
files do not produce reusable partial results. Reopening the same selection can
reuse unchanged complete measurements and scans changed files again. Writing
tags rechecks every selected input, including untagged WAV album members.

The encoding queue saves completed measurements alongside validated staged
outputs. An album waits until all expected members of that preset are encoded
and scanned. The queue writes and checks tags before it saves publication
hashes, and it never retags a published file after saving its checks. A restart can
resume tagging/publication without re-encoding already scanned members.
Failed or cancelled tag writes remove their unfinished copy. After an interrupted
process, retry clears that private copy before writing again; recorded, validated
tag copies remain available for publication.

Cancelling an album cancels the unfinished batch and retains resumable inputs.
Discarding an album removes the unfinished batch together; published files and
user inputs remain. The queue's normal source-ownership checks still apply.

New PCM outputs from extraction, splitting and repair discard inherited gain
tags before encoding. MP3 re-encoding also discards them. Lossless file conversion
can preserve existing values when decoded audio is unchanged. Editor changes and
saves clear old measurements, including the in-memory tags used for audition.
Choose automatic scanning or scan the saved files to replace cleared values.

## Offline use and checks

The virtual workspace uses the same paths. Choose the short test disc, enable
album scanning in a FLAC or MP3 preset, extract, then open the resulting files in
Tools → ReplayGain or Process Audio. No lookup service or physical drive is
required. The full demo album is also supported; its PCM is generated on demand.

Tests cover real FLAC/MP3 tagging with unchanged compressed bytes, album waiting
and restart, cancellation and discard, conversion, CUE splitting, virtual
extraction, profile persistence, UI state, and playback modes. Frozen FFmpeg
measurements are under `tests/fixtures/loudness`; adversarial gate and playback
lifecycle cases are in `tests/loudness/test_algorithm_review.py`.

References:

- [libebur128 API and implementation](https://github.com/jiixyj/libebur128/tree/v1.2.6)
- [rsgain ReplayGain 2 conventions](https://github.com/complexlogic/rsgain)
- [FFmpeg ebur128 filter](https://ffmpeg.org/ffmpeg-filters.html#ebur128-1)

ALAC and Opus also support scanning and tagging. ALAC uses ReplayGain fields;
Opus uses standard R128 gain fields. Their reference-level conversion, mandatory
Opus header gain and clipping policy are described in [ALAC and Opus](ALAC_OPUS.md).
