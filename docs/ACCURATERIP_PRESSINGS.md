# AccurateRip pressing offsets

Verification checks the original alignment first, then compares complete
AccurateRip v1 checksum windows at offsets from −2,939 through +2,939 stereo
sample frames. A positive comparison offset selects later source samples. It
does not change the drive correction, track boundaries or output PCM.

The original v1/v2 checksums, matches and status remain in `VerificationResult`.
The separate `pressings` result records the search radius, number of fully
checked offsets and every confirmed nonzero offset. The UI says **Verified at
offset** when only the shifted comparison succeeds. Logs print the offset,
checksum and confidence; the manifest keeps all matches if the human report's
eight-line limit is exceeded. Multiple matches never choose a drive correction.

A shifted match is not reported as "accurately ripped". The audio agrees with
a pressing in the database, but not where this drive's offset correction puts
it, so the cause may be another pressing or a wrong correction. The EAC-format
body reports the track by its fixed-offset result, usually `Cannot be verified
as accurate`, and counts it in EAC's categories. The OpenAudioCopy section
lists `Matches another pressing (confidence N)  [checksum]  (AR v1, offset
±N samples)` under the track and counts such tracks on their own line, `N
track(s) matching another pressing at a shifted offset`. See
[AccurateRip reporting](ACCURATERIP_LOGS.md).

## Calculation and reference behavior

The implementation follows the `CRC(iTrack, oi)` method of the CUETools
AccurateRip library shipped with EAC. Its `CRCV2` method checks the original
alignment. The
[upstream implementation at the reviewed commit](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs)
provides the same shifted v1 calculation and search bound. This is checksum
verification, not waveform alignment or an extension of v2 to shifted reads.

Each PCM stereo frame is an unsigned little-endian 32-bit word. For a track
starting at absolute frame `s`, original checksum interval `[a, b)` and offset
`d`, the shifted checksum is:

```text
sum((p - s - d + 1) * sample[p] for p in [a + d, b + d)) modulo 2^32
```

The first track excludes its first 2,939 frames; the last track excludes its
last 2,940. Trimming moves the interval, not the track-relative weights.
Internal-track comparisons can include adjacent-track audio.

`core/verification/accuraterip/pressings.py` retains prefix sums only near the
two interval endpoints. `accuraterip_sums` in the existing portable C++ kernel
handles intervening PCM blocks. Retained array payload is at most 141,096 bytes
per track, independent of its duration. Searches check cancellation regularly.
Neither an additional decoder nor a .NET runtime is needed.

OAC keeps its established confidence policy: the highest positive count for a
matching checksum, without summing repeated records. Zero-confidence records
cannot verify audio. A calculated zero remains valid at the original alignment,
but zero never establishes a pressing offset. This follows upstream's distinction
between ordinary matching and using a checksum to identify an offset.

## Reading, coverage and recovery

The extraction stream feeds the accumulator before clipping blocks to the
original verification interval. Additional prefix/suffix samples, when needed,
use the existing addressed reader and sample correction. They are best-effort
checksum reads, separate from required extraction audio. They never enter output
files, secure-reading history, Test/Copy independence measurements or the retained
CTDB repair source. No extra reads occur without an available database snapshot.

An unreadable or malformed context response leaves the affected offsets
unchecked. Cancellation, removal, replacement and disconnection still stop the
job. Missing and silence-padded samples cannot contribute to a successful shifted
comparison, even if their numeric checksum matches a record.

Tracks, images, indices, Test & Copy, and ranges containing complete tracks use
the same comparison. Partial-track ranges and catalog excerpts remain incomplete
for full-track verification. Saved-rip verification streams each input once to
EOF, retaining whole-file decoder validation and using adjacent files where
available. Saved-rip repair repeats this verification after patching.

Extraction's CTDB repair explicitly reports that AccurateRip was not rechecked;
it does not invent a post-repair result.

## Validation and offline use

Scalar weighted-sum tests cover block sizes, first/last-track weights, short
tracks, missing intervals and search endpoints. Pipeline tests compare unchanged
PCM across track/image/index/range Test & Copy, serialized results, optional-read
failures, media changes, cached context and shifted recovery boundaries. Saved-rip
tests verify persisted results and repeat checks after CTDB repair.

Choose **AccurateRip matches other pressing offsets** in the virtual-disc dialog.
Every bundled album has frozen responses at +47 (confidence 12) and −113
(confidence 7), while the simulated drive correction stays zero. Regenerate them
with `scripts/build_pressing_demo.py` from clean authored audio. They exercise
integration; the scalar fixtures supply independent algorithm expectations.
