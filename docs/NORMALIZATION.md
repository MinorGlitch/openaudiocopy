# Peak analysis and normalization

**EAC Options → Normalize** controls optional peak normalization. Every extraction
measures both signed 16-bit channels over each complete output file, including the
last partial sector. A track file has its own peak; an image or selected range has
one peak across its entire file; each index and catalog excerpt has its own peak.
This is peak normalization, not loudness normalization or ReplayGain tagging.

The default is disabled. Enabled defaults are a 98% target and an 85–99% unchanged
interval. Percentages map to integer amplitudes with `percent * 32767 // 100`.
Normalization applies only when a nonzero source peak lies strictly outside that
interval. Threshold equality and silence leave samples unchanged. A zero target
is valid and silences audio when the threshold condition applies.

For each signed word, the gain pass computes
`clamp_s16(trunc_toward_zero(word * target_amplitude / source_peak))`.
Both channels share one gain, preserving stereo balance. No dither, interpolation,
resampling or floating-point rounding is introduced.

## Shared pipeline

1. The existing reader performs offsets, gap/range selection and recovery, retaining
   its original read checksums and AccurateRip/CTDB results.
2. `ProcessingSink` measures the selected source peak and hashes input independently.
   Optional silence trimming selects the retained interval before catalog fades.
3. When normalization or trimming is enabled, raw selected PCM goes into a temporary
   file owned by the caller's `ExitStack`. Once the complete peak and bounds are known,
   a bounded, cancellable pass reads that interval, applies file-relative fade-out
   then fade-in using its actual length, and applies gain. No optical reread occurs.
   See [silence trimming](SILENCE_TRIMMING.md) for the shared processing rules.
4. WAV publication and every encoder receive the same final PCM and expected digest.
   Encoder retry uses that already-processed PCM file and does not apply gain again.
5. CTDB repair validates repaired source PCM against its CRC and recovery signatures,
   measures a new peak and renders through the same processor. Original Test/Copy
   results and their log remain historical; repair adds its own outcome.

The core owns immutable settings, gain decisions and PCM processing. The job owns
stream lifetimes and progress; the profile mapper and Qt controls only supply typed
choices. Encoders do not implement normalization. Temporary working audio is removed
on completion, failure or cancellation. There is one final output set. Failed codec
jobs retain only the processed PCM already required for encoding retry.

## Results and logs

Human-readable logs use EAC's `Normalize to` header and `Peak level` result field,
with source peak percentages truncated to one decimal. Source Test/Copy CRCs remain
read results; output CRCs are reported separately when normalization is enabled.
Catalog retains its existing explicit rendered/source CRC convention. Range logs
use whole-range checksums; index reports preserve EAC's index result structure.
Source coverage warnings qualify a peak only when padding overlaps
that file's measured source interval in the same pass. Index files do not inherit
warnings from other indices of their track.
The main grid shows the measured source peak per track, including tracks feeding an
image or split index files. Range and catalog extraction preserve existing whole-track
peaks instead of replacing them with excerpt measurements.

The manifest stores source/output peaks and the exact rational gain and decision
for each completed file pass and published output. Source verification never claims
that normalized output is a bit-identical disc rip. Detailed processing facts remain
in the manifest rather than adding technical controls to the progress dialog.

## Virtual workspace

The existing clean albums contain quiet stereo chords and exercise amplification
with the default thresholds. Select **EAC Options → Normalize**, then use ordinary
track, image, range, index or catalog commands. The short album supports full offline
AccurateRip and CTDB checks while normalized output differs from source. The full
album supports realistic durations; catalog mode offers a quick sample. CD Extra
uses the same audio-session boundaries. **Persistent damage · CTDB repair** exercises
the same repaired-source gain recalculation. Frozen service responses remain based
on clean source audio; enabling normalization does not modify demo PCM or responses.

Final validation included a 2,509-test macOS suite, focused checks after the final
grid/log changes, and 97 Linux checks covering normalization, peak kernels, encoding,
repair, Qt integration and offline demo services. Two independent verifiers finished
without remaining findings; their range-CRC display finding was fixed. Ruff,
formatting and Pyrefly passed. Physical-drive and Windows runtime validation were
not part of this milestone.
