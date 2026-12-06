# Catalog excerpts and PCM processing

**Action → Copy Selected Tracks Catalog → Uncompressed / Compressed** creates
one short excerpt per checked audio track. **EAC Options → Catalog** controls
start position, requested length, fade-in and fade-out in whole seconds. The
defaults are 60, 15, 2 and 2. Each fade must fit the requested length, and fades
may overlap. OAC rejects invalid combinations before saving or planning.

The command uses the normal folder chooser and extraction progress, the
configured secure or burst strategy, offset correction, gap policy, naming and
output presets. Discovery checks the selected tracks and any neighbouring
pregaps needed to bound their audio under the gap policy and drive correction.
It works from the actual excerpt, so an unchecked neighbour can supply
correction samples without its unrelated boundaries being required. The planner
recomputes the same requirements after discovery. A required boundary that is
still unresolved stops extraction before it reads or pads audio. Catalog output
never creates a CUE sheet or requests higher indices. The main grid's
whole-track CRCs stay unchanged. Skip, cancellation, shutdown and playback
handoff use the ordinary extraction controls.

## Boundaries and fades

The catalog planner starts with the ordinary gap-adjusted track interval. It
advances by the configured start only if **start + offset + length is strictly
before the track end**. Otherwise it starts at the beginning of that interval.
It then clips the end to the requested length, or keeps the shorter track. This
matches EAC, including for an offset and length that fit exactly.

Fades are stereo, signed 16-bit and relative to each output file. Fade-out is
applied before fade-in. Each step truncates signed division toward zero. With
file-relative frame `p`, actual file length `N`, and configured fade lengths
`Fout` and `Fin` in frames:

```
if Fout > 0 and p > N - Fout: sample = trunc(sample * (N - p) / Fout)
if p < Fin:                  sample = trunc(sample * p / Fin)
```

On a short track the fades keep their configured durations. The first frame of
a positive fade-in is zero, and the last stored fade-out frame need not be
zero. Samples are never interpolated. The processor uses the absolute file
position, so buffer sizes cannot change the result.

## Responsibilities and results

- `core/models/catalog.py` validates user choices, and `preferences/catalog.py`
  maps persisted settings. `core/planning/catalog.py` selects the excerpt.
- `AudioFile.processing` declares typed processing for that file. `FileRouter`
  routes corrected source samples into `ProcessingSink`, which runs the
  streaming `PcmProcessor` before the normal PCM spool and encoder queue.
- Source-read checksums and coverage are calculated before processing. Each
  `FilePassResult` also stores its source digest and rendered digest. Test &
  Copy compares source checksums, so a fade cannot hide a disagreement.
- WAV output and every encoder use the same rendered PCM. Lossless output
  validation uses the rendered digest. When encoding fails, the job keeps this
  processed PCM for the retry, which neither reads nor fades it again.
- CTDB repair validates the repaired source against the reference before it
  publishes files through the same processor and codecs. The log and manifest
  keep the original read results, and repaired outputs are a separate outcome.

Catalog reads fetch no extra program audio only for verification. A partial
track is Incomplete for AccurateRip. A partial program is Incomplete for CTDB
and cannot offer repair. The engine may still verify the source reads of
complete short tracks, and progress labels these as **Source** verification.
Whole-program verification requires complete full-track coverage, including the
applicable pregaps. None of these source results verifies a faded catalog file.

Human logs keep EAC's ordinary track sections. Their Test/Copy CRC is that of
the rendered file, and they give a separate Source Test/Copy CRC. They state the
catalog settings and make no AccurateRip or CTDB rip claim for catalog outputs.
The native manifest records source verification and per-file processing. The
logs contain no fabricated figures for unmeasured peak or quality.

## Virtual support and validation

The full Horizons album shows the ordinary 60-second start and 15-second
excerpt. The Quick and mixed-mode Night albums test the short-track fallback
and session boundaries. All of them work offline through the demo device and
the closed service transport, with PCM generated on demand. The UI has no fake
success path for them. A new processing stage must keep the same virtual
support.

Tests compare exact PCM with independent scalar arithmetic, frozen original
values, multiple read sizes, both channels, overlapping fades, gap policies,
source and output digests, metadata, multiple FLAC presets, repair,
cancellation and read and write failures. Qt tests cover accepted and rejected
settings and both commands. Physical-drive validation is still deferred.
