# CD pre-emphasis and de-emphasis

Use **Action → Detect Pre-emphasis…** to compare the TOC indication with
subchannel Q for each audio track. The dialog starts its scan on opening. Apply
keeps the results for the current insertion. Each track can use its detected
indication or an explicit present/absent override. An override keeps the
observations and is not saved as a permanent drive property.

TOC and subchannel indications are separate. Q observations must identify the
requested track, program area and a nearby address, and detection requires two
distinct positions. Stale repeated positions cannot establish an indication.
An unsupported Q read leaves that observation unknown, and a valid TOC
indication is kept. A disagreement stays conflicting until the user resolves
it. Detection does not infer emphasis from how the music sounds.

## Original and listening copies

The default output keeps the samples as read from the disc. Test/Copy CRCs,
AccurateRip and CTDB always use those original samples. Playback applies CD
50/15 µs de-emphasis where the resolved indication says it is present. Unknown
or conflicting regions play unchanged. Volume and optional ReplayGain act after
that correction. ReplayGain scanning measures the audio with the same
correction applied. A scan decodes the complete file once and applies the
correction to incoming PCM blocks. It keeps the decoder integrity checks and
declared-length validation. Cached scans without this complete-stream check are
recomputed.

In **Output Presets**, enable **Apply de-emphasis to flagged audio** for a
listening copy. This works with WAV, FLAC, MP3, ALAC and Opus through one shared
PCM stage. Separate original and corrected presets may run from the same read.
Corrected export refuses unknown or conflicting regions. Output validation
checks the corrected samples. The manifest records `deemphasis_applied`
separately from drive verification. The extraction log reports the correction
apart from the original Test/Copy results.

The correction runs after the file processing steps, which are catalog fades,
normalization and trimming. It runs before encoding and final-output
ReplayGain. Each exported file starts with zero filter history, like a
standalone SoX `deemph` invocation. Separately corrected range and index files
are therefore **not** promised to join sample-identically to a corrected whole
image. Within one file, adjacent emphasized regions share history, and a change
to ordinary audio resets it. Playback seeking warms the filter with up to 256
preceding frames in the same emphasized region, then discards those warm-up
samples. Each requested playback range uses one continuous decoder stream.
Emphasis boundaries change filtering within its incoming blocks without
restarting the decoder.

## Flags, CUE and saved files

Uniform files use `PRE_EMPHASIS=1/0`. Corrected files also carry
`DEEMPHASIS=50/15us`, and must not be corrected again. Mixed images use
`OAC_EMPHASIS_RANGES`, a bounded JSON list of `[start, end, state]` intervals in
decoded stereo sample frames. This is an OAC extension, and other players may
ignore it. CUE `FLAGS PRE` is the interoperable per-track indication.
For a saved file with a known but missing indication, use the tag editor to set
`PRE_EMPHASIS` to `1` or `0` before requesting a corrected export.
Changing or removing an emphasis declaration in the tag editor removes that
file's existing ReplayGain and R128 results, including album gains and peaks.
The review reports this removal. Rescan the album to obtain gains for the new
playback settings. Unchanged declarations and unrelated edits keep the gains.

If emphasis changes inside a single CUE track, an ordinary CUE cannot record
that change. This includes transitions between unknown or conflicting audio and
ordinary audio. In that case OAC refuses to split to raw untagged audio with a
CUE. Use a tagged format or an explicitly corrected copy. OAC does not invent
extra CUE tracks to work around this limitation. Correction still requires
unknown or conflicting indications to be resolved first. A uniform unresolved
track can be kept with `REM PRE_EMPHASIS`. A CUE without an emphasis declaration
does not resolve explicitly unknown intervals in its tagged source files.
This check and the exported track declarations describe the audio that is kept.
An omitted pregap neither constrains nor relabels the remaining samples.

Original CUE sheets keep `FLAGS PRE`. Corrected CUE sheets clear it and record
the correction in REM metadata. Import combines CUE controls with embedded
indications. An embedded completed correction prevents an older CUE from
causing a second correction. Explicit contradictions stay unresolved. The
editor keeps interval positions through slicing, splicing, reversing, undo and
saving. Modifying audio still invalidates old ReplayGain results.
Pasted audio keeps its own emphasis state. Untagged clipboard audio stays
unknown even when it replaces exactly the same number of frames. Audio effects
keep or move the selected samples' indications explicitly.
Editor saves and selection exports write the current snapshot's indications,
including no indications for untagged audio pasted into an empty document.
They never restore emphasis tags from the original file. Undo and redo restore
the indications with the corresponding samples.
The editor refuses to reverse only one channel across an emphasis boundary,
because the result would need different emphasis indications for the two
channels. A corrected copy can be edited normally.

A WAV file does not store these tags. To keep emphasized audio, keep the
companion CUE or use a tagged format. Opening a bare WAV in the file editor
does not search neighboring CUE sheets or guess its emphasis state. Disabling
metadata tags on other formats has the same limitation. A corrected WAV
contains the corrected samples and no embedded record of the correction.

## Implementation and references

- `core/models/emphasis.py`: observations, overrides and sample intervals.
- `core/layout/emphasis.py`: bounded Q acquisition and validation. Hardware
  adapters keep their read ownership, cancellation and media checks.
- `core/pcm/emphasis.py`: streaming correction. The arithmetic kernel releases
  Python's GIL and keeps independent floating-point history for each channel.
- `core/planning/emphasis.py`: project track/pregap indications onto output files.
- `core/playback/emphasis.py`: shared audible streaming and seek warm-up.
- `encoding/emphasis.py`: optional correction after source validation, before any
  codec. Queue records keep all choices for restart.

EAC writes `FLAGS PRE` in its CUE sheets for tracks whose TOC entry has the
pre-emphasis bit set. Whether EAC itself removes pre-emphasis has not been
established, so OAC does not claim to match EAC here.

[CUERipper's Q scan](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.Ripper.SCSI/SCSIDrive.cs#L430)
and [cdrdao's mismatch handling](https://github.com/cdrdao/cdrdao/blob/4b9e97fba355bb4e19ced1a9829caa318b9eb3bf/dao/CdrDriver.cc#L2299)
were consulted. OAC keeps conflicting observations as they are. It does not OR
them together or discard either one.

The filter implements the 44.1 kHz high-shelf approximation used by
[SoX](https://github.com/chirlu/sox/blob/42b3557e13e0fe01a83465b672d89faddbe65f49/src/biquads.c#L152):
5283 Hz, slope 0.4845, gain −9.477 dB. It approximates
`H(s) = (1 + 15µs·s) / (1 + 50µs·s)` to about 0.06 dB through 20 kHz.
The filter history stays in floating point, and only delivered PCM is rounded
and clipped. SoX is used only as a test reference, and OAC does not need it at
runtime. Authored test PCM and its independent SoX output are frozen in
`tests/fixtures/emphasis`.

## Offline validation

Virtual conditions **Pre-emphasis on alternate tracks**,
**Conflicting pre-emphasis indications** and
**Pre-emphasis · subchannel unavailable** test the ordinary TOC/Q commands,
override, playback and export paths. They change only control indications. The
frozen verification audio and service answers stay the same. The realistic
albums are still generated on demand. Real-drive support and unusual subchannel
behavior still need physical validation on each OS.
