# AccurateRip pressing offsets

Verification checks the original alignment first, then compares complete
AccurateRip v1 checksum windows at offsets from −2,939 to +2,939 stereo sample
frames. A positive comparison offset selects later source samples. The
comparison leaves the drive correction, track boundaries and output PCM
unchanged.

The original v1/v2 checksums, matches and status stay in `VerificationResult`.
The separate `pressings` result records the search radius, number of fully
checked offsets and every confirmed nonzero offset. The UI says **Verified at
offset** when only the shifted comparison succeeds. Logs print the offset,
checksum and confidence. When there are more matches than the human report's
eight-line limit, the manifest keeps all of them. Several matches never set a
drive correction.

OAC never reports a shifted match as "accurately ripped". The audio agrees with
a pressing in the database at a position other than the one this drive's offset
correction gives. The cause may be another pressing or a wrong correction. The
EAC-format body reports the track by its fixed-offset result, usually `Cannot be
verified as accurate`, and counts it in EAC's categories. The OpenAudioCopy section
lists `Matches another pressing (confidence N)  [checksum]  (AR v1, offset
±N samples)` under the track and counts such tracks on their own line, `N
track(s) matching another pressing at a shifted offset`. See
[AccurateRip reporting](ACCURATERIP_LOGS.md).

## Calculation and reference behavior

The implementation follows the `CRC(iTrack, oi)` method of the CUETools
AccurateRip library shipped with EAC. Its `CRCV2` method checks the original
alignment. The
[upstream implementation at the reviewed commit](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs)
provides the same shifted v1 calculation and search bound. The search compares
checksums only. It does no waveform alignment and does not extend v2 to shifted
reads.

Each PCM stereo frame is an unsigned little-endian 32-bit word. For a track
starting at absolute frame `s`, original checksum interval `[a, b)` and offset
`d`, the shifted checksum is:

```text
sum((p - s - d + 1) * sample[p] for p in [a + d, b + d)) modulo 2^32
```

The first track excludes its first 2,939 frames, and the last track excludes its
last 2,940. Trimming moves the interval and leaves the track-relative weights
unchanged. Internal-track comparisons can include adjacent-track audio.

`core/verification/accuraterip/pressings.py` retains prefix sums only near the
two interval endpoints. `accuraterip_sums` in the existing portable C++ kernel
handles the PCM blocks in between. The retained arrays hold at most 141,096
bytes per track, whatever the track's duration. Searches check cancellation
regularly. The search needs no additional decoder and no .NET runtime.

OAC keeps its confidence policy. Confidence is the highest positive count for a
matching checksum, and OAC does not sum repeated records. Zero-confidence
records cannot verify audio. A calculated checksum of zero is still valid at the
original alignment, but a zero never establishes a pressing offset. The upstream
library draws the same line between ordinary matching and using a checksum to
identify an offset.

## Reading, coverage and recovery

The extraction stream feeds the accumulator before clipping blocks to the
original verification interval. When the search needs samples before or after
the interval, OAC reads them with the existing addressed reader and sample
correction. These are best-effort checksum reads, kept apart from the audio the
extraction requires. They never enter output files, secure-reading history,
Test/Copy independence measurements or the retained CTDB repair source. OAC makes
these extra reads only when a database snapshot is available.

An unreadable or malformed context response leaves the affected offsets
unchecked. Cancellation, removal, replacement and disconnection still stop the
job. Missing and silence-padded samples cannot contribute to a successful shifted
comparison, even if their numeric checksum matches a record.

Tracks, images, indices, Test & Copy, and ranges containing complete tracks use
the same comparison. Partial-track ranges and catalog excerpts stay incomplete
for full-track verification. Saved-rip verification streams each input once to
EOF. It keeps whole-file decoder validation and uses adjacent files where they
exist. Saved-rip repair repeats this verification after patching.

After a CTDB repair during extraction, the result states that AccurateRip was
not rechecked. OAC reports no AccurateRip result for the repaired audio.

## Validation and offline use

Scalar weighted-sum tests cover block sizes, first/last-track weights, short
tracks, missing intervals and search endpoints. Pipeline tests compare unchanged
PCM across track/image/index/range Test & Copy, serialized results, optional-read
failures, media changes, cached context and shifted recovery boundaries. Saved-rip
tests verify persisted results and repeat checks after CTDB repair.

Choose **AccurateRip matches other pressing offsets** in the virtual-disc dialog.
Every bundled album has frozen responses at +47 (confidence 12) and −113
(confidence 7). The simulated drive correction stays zero. Regenerate the
responses with `scripts/build_pressing_demo.py` from clean authored audio. They
test integration. The scalar fixtures supply the independent expected values for
the algorithm.
