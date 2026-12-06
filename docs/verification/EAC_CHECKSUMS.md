# Native checksum results and EAC import rules

`core/models/checksums.py` defines one result type for imported history and new
extractions. It records track, algorithm, PCM format, zero-sample policy,
purpose, value, origin, optional extraction-run ID, coverage and result presence.
The engine's `PcmDigest` is an intermediate accumulator summary for output
integrity. The result model adds purpose and source. New job manifests include
these structured results. The native SQLite library stores the same values in
`checksum_results` and has no packed source-format field.

## Stored pair order: Copy, then Test

Imported checksum pairs store Copy first and Test second. A stored zero cannot
distinguish a real zero checksum from an absent result. Import keeps that value
and marks its presence as unknown. It does not claim that the read completed.

## Calculation and audio selection

PCM CRCs use CRC-32/ISO-HDLC with reflected polynomial `0xEDB88320`, initial state
`0xFFFFFFFF` and final complement. Signed 16-bit samples enter low byte first.
Zero samples stay part of the checksum. The native accumulator uses `zlib.crc32`.

The pipeline records checksums of the selected, offset-corrected source PCM
before processing, of the retained interval after silence trimming, and of the
final rendered output. Logs label these scopes separately. Trimming or other
processing cannot hide a raw-read mismatch, and the log always reports missing
coverage. See [silence trimming](../extraction/SILENCE_TRIMMING.md).

Fixed regression vectors in `tests/fixtures/pcm_checksums.json` cover empty input,
silence, asymmetric zero channels, signed extrema, byte patterns, and several
block sizes. [The fixture directory](../../tests/fixtures/accuraterip/README.md)
documents the AccurateRip vectors.

## Historical context stays unknown

The original `CDData` schema does not record the checksum's extraction-run ID,
program version, zero-sample policy, read offset, exact sample coverage, gap
choice or processing history. Complete TOC metadata and today's profile cannot
recover those historical facts. Imported results therefore have EAC origin and
Copy/Test purpose, but unknown policy and null coverage/run ID.

`compare_checksums` returns a match or mismatch only for equal known
definitions, the same disc and track, and equal coverage, with confirmed
presence. Otherwise it returns `not-comparable`. It does not create an
AccurateRip/CTDB verification result or upgrade imported history to a newly
verified rip. Later imported or measured information can establish context
through the native model. Unknown context never requires keeping an opaque
legacy payload.

## AccurateRip calculations and native results

The streaming accumulator treats each signed stereo pair as an unsigned
little-endian 32-bit word. With one-based track position `i`, v1 adds
the low 32 bits of `word * i`, and v2 adds both 32-bit halves. Both sums wrap to
32 bits. Zero-valued samples keep their positions and weights.

The first audio track skips 2939 frames and starts at weight 2940. The last
audio track excludes its final 2940 frames. Flags use the entire audio TOC even
when only one track is selected. Gap policy changes the output file range.
AccurateRip uses the track span from INDEX 01 to the end given by the TOC.

The native algorithms are `accuraterip-v1` and `accuraterip-v2`, with purpose
`verification`. Their coverage is the actual trimmed checksum window in
disc-relative frames. The TOC fingerprint and track number establish the
track weight origin. The result keeps the read correction and run identity. A
complete calculated zero has `presence = recorded`. When frames inside the
window are missing, OAC creates no usable native result. OAC reports missing
frames outside the window separately, as incomplete output coverage.

Database matching accepts any complete checksum, including zero, when a matching
record has positive confidence. It scans all records and keeps the largest
reported matching confidence per version. It does not add duplicate counts. A
zero-count, zero-CRC record is a placeholder. Unconfirmed matches cannot establish
verification or hide later confirmed matches. These explicit native states
replace EAC's zero sentinel and first-match behavior on purpose, and no
compatibility switch restores EAC's behavior.

[CUETools' implementation](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs#L28-L39)
also inspects all records and allows zero in ordinary matching.
OpenAudioCopy does not adopt CUETools' confidence summation. Read offset
detection excludes zero checksums when it chooses an offset, as
[CUETools' shifted-match path](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs#L1097-L1117)
does. A record whose offset checksum is zero takes no part in the search; see
[online verification](ONLINE_VERIFICATION.md).
