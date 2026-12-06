# Peak analysis and normalization

**EAC Options → Normalize** controls optional peak normalization. Every extraction
measures both signed 16-bit channels over each complete output file, including the
last partial sector. A track file has its own peak; an image or selected range has
one peak across its entire file; each index and catalog excerpt has its own peak.
This is peak normalization. It scales samples to a peak target and does not
measure loudness or write ReplayGain tags.

The default is disabled. Enabled defaults are a 98% target and an 85 to 99%
unchanged interval. Percentages map to integer amplitudes with `percent * 32767 // 100`.
Normalization applies only when a nonzero source peak lies strictly outside that
interval. Threshold equality and silence leave samples unchanged. A zero target
is valid and silences audio when the threshold condition applies.

For each signed word, the gain pass computes
`clamp_s16(trunc_toward_zero(word * target_amplitude / source_peak))`.
Both channels share one gain, so the stereo balance stays the same. The pass
adds no dither, interpolation, resampling or floating-point rounding.

## Shared pipeline

1. The reader applies offsets, gap/range selection and recovery, and keeps its
   original read checksums and AccurateRip/CTDB results.
2. `ProcessingSink` measures the selected source peak and hashes input independently.
   Optional silence trimming selects the retained interval before catalog fades.
3. When normalization or trimming is enabled, raw selected PCM goes into a temporary
   file owned by the caller's `ExitStack`. Once the complete peak and bounds are known,
   a bounded, cancellable pass reads that interval, applies file-relative fade-out
   then fade-in using its actual length, and applies gain. It does not reread the
   disc.
   See [silence trimming](../extraction/SILENCE_TRIMMING.md) for the shared processing rules.
4. WAV publication and every encoder receive the same final PCM and expected digest.
   Encoder retry uses that already-processed PCM file and does not apply gain again.
5. CTDB repair validates repaired source PCM against its CRC and recovery signatures,
   measures a new peak and renders through the same processor. Original Test/Copy
   results and their log remain historical; repair adds its own outcome.

The core owns immutable settings, gain decisions and PCM processing. The job owns
stream lifetimes and progress; the profile mapper and Qt controls only supply typed
choices. Encoders do not implement normalization. The job removes temporary
working audio on completion, failure or cancellation. There is one final output set. Failed codec
jobs retain only the processed PCM already required for encoding retry.

## Results and logs

Human-readable logs use EAC's `Normalize to` header and `Peak level` result field,
with source peak percentages truncated to one decimal. Source Test/Copy CRCs remain
read results; the log reports output CRCs separately when normalization is
enabled. Catalog extraction keeps its explicit rendered/source CRC convention. Range logs
use whole-range checksums; index reports preserve EAC's index result structure.
Source coverage warnings qualify a peak only when padding overlaps
that file's measured source interval in the same pass. Index files do not inherit
warnings from other indices of their track.
The main grid shows the measured source peak per track, including tracks feeding an
image or split index files. Range and catalog extraction keep the whole-track
peaks already shown; excerpt measurements do not replace them.

The manifest stores source/output peaks and the exact rational gain and decision
for each completed file pass and published output. Source verification never claims
that normalized output is a bit-identical disc rip. The manifest holds the
detailed processing facts, and the progress dialog shows no extra technical
controls for them.

## Virtual workspace

The clean virtual albums contain quiet stereo chords and test amplification
with the default thresholds. Select **EAC Options → Normalize**, then use ordinary
track, image, range, index or catalog commands. The short album supports full offline
AccurateRip and CTDB checks while normalized output differs from source. The full
album supports realistic durations; catalog mode offers a quick sample. CD Extra
uses the same audio-session boundaries. **Persistent damage · CTDB repair** tests
the same repaired-source gain recalculation. Frozen service responses remain based
on clean source audio; enabling normalization does not modify demo PCM or responses.

Final validation included a 2,509-test macOS suite, focused checks after the final
grid/log changes, and 97 Linux checks covering normalization, peak kernels, encoding,
repair, Qt integration and offline demo services. Two independent verifiers finished
without remaining findings; their range-CRC display finding was fixed. Ruff,
formatting and Pyrefly passed. Physical-drive and Windows runtime validation were
not part of this milestone.
