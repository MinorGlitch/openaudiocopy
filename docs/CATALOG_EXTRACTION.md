# Catalog excerpts and PCM processing

**Action → Copy Selected Tracks Catalog → Uncompressed / Compressed** creates
one short excerpt per checked audio track. **EAC Options → Catalog** controls
start position, requested length, fade-in and fade-out in whole seconds. Defaults
are 60, 15, 2 and 2. Each fade must fit the requested length; overlapping fades
are permitted. Invalid combinations are rejected before saving or planning.

The command uses the normal folder chooser and extraction progress, configured
secure/burst strategy, offset correction, gap policy, naming and output presets.
Discovery checks the selected tracks and any neighbouring pregaps needed to
bound their audio under the gap policy and drive correction. It uses the actual
excerpt, so an unchecked neighbor can supply correction samples without requiring
unrelated boundaries. The same requirements are recomputed after discovery;
unresolved required boundaries stop extraction before it reads or pads audio.
Catalog output never creates a CUE sheet or requests higher indices.
The main grid's whole-track CRCs
are preserved. Skip, cancellation, shutdown and playback handoff use the existing
extraction controls.

## Boundaries and fades

The catalog planner starts with the ordinary gap-adjusted track interval. It
advances by the configured start only if **start + offset + length is strictly
before the track end**. Otherwise it falls back to the beginning of that interval.
It then clips the end to the requested length, or keeps the shorter track. This
preserves EAC's behavior even for an offset/length that fits exactly.

Fades are stereo, signed 16-bit and relative to each output file. Fade-out is
applied before fade-in. Each step truncates signed division toward zero. With
file-relative frame `p`, actual file length `N`, and configured fade lengths
`Fout` and `Fin` in frames:

```
if Fout > 0 and p > N - Fout: sample = trunc(sample * (N - p) / Fout)
if p < Fin:                  sample = trunc(sample * p / Fin)
```

Short tracks keep the configured fade durations rather than scaling them to the
shorter output. The first frame of a positive fade-in is zero; the last stored
fade-out frame need not be zero. Samples are never interpolated. The processor
uses absolute file position, so buffer sizes cannot change the result.

## Responsibilities and results

- `core/models/catalog.py` validates user choices; `preferences/catalog.py` maps
  persisted settings. `core/planning/catalog.py` selects the excerpt.
- `AudioFile.processing` declares typed processing for that file. The existing
  `FileRouter` routes corrected source samples into `ProcessingSink`, which uses
  the streaming `PcmProcessor` before the normal PCM spool and encoder queue.
- Source-read checksums and coverage are calculated before processing. Each
  `FilePassResult` additionally stores its source digest and rendered digest.
  Test & Copy compares source checksums, so a fade cannot erase a disagreement.
- WAV output and every encoder consume the same rendered PCM. Lossless output
  validation uses the rendered digest. Failed encoding retains this processed
  PCM for retry, without reading or fading it again.
- CTDB repair validates the repaired source against the reference before publishing
  files through the same processor and codecs. Original read results remain in
  the log and manifest; repaired outputs are a separate outcome.

Catalog reads do not fetch extra program audio solely for verification. A partial
track is Incomplete for AccurateRip; a partial program is Incomplete for CTDB and
cannot offer repair. Complete short-track source reads may still be verified in
the engine; progress explicitly labels these as **Source** verification. Whole
program eligibility requires complete full track coverage, including the
applicable pregaps. None of these source results verifies a faded catalog file.

Human logs retain EAC's ordinary track sections and use Test/Copy CRC for the
rendered file, with a separate Source Test/Copy CRC. They declare catalog settings
and suppress AccurateRip/CTDB rip claims for catalog outputs. The native manifest
records source verification and per-file processing. Unmeasured peak/quality
figures are not fabricated.

## Virtual support and validation

The full Horizons album demonstrates the ordinary 60-second start and 15-second
excerpt. Quick and mixed-mode Night albums exercise short-track fallback and
session boundaries. All work offline through the existing demo device and closed
service transport, with PCM generated on demand. No new fake UI success path is
used. New processing stages must retain the same virtual support.

Tests compare exact PCM with independent scalar arithmetic, frozen original
values, multiple read sizes, both channels, overlapping fades, gap policies,
source/output digests, metadata, multiple FLAC presets, repair, cancellation and
read/write failures. Qt tests cover accepted/rejected settings and both commands.
Physical drive validation remains deferred.
