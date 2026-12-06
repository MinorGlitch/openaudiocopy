# Native checksum results and EAC import rules

`core/models/checksums.py` defines one result type for imported history and new
extractions. It records track, algorithm, PCM format, zero-sample policy,
purpose, value, origin, optional extraction-run ID, coverage and result presence.
The engine's `PcmDigest` is an intermediate accumulator summary used for output
integrity; the result model adds purpose and source. New job manifests
include these structured results. The native SQLite library stores the same
values in `checksum_results`, without a packed source-format field.

## Stored pair order: Copy, then Test

Imported checksum pairs store Copy first and Test second. A stored zero cannot
distinguish a real zero checksum from an absent result. Import retains that value
with unknown presence rather than claiming that the read completed.

## Calculation and audio selection

PCM CRCs use CRC-32/ISO-HDLC with reflected polynomial `0xEDB88320`, initial state
`0xFFFFFFFF` and final complement. Signed 16-bit samples enter low byte first;
zero samples remain part of the checksum. The native accumulator uses `zlib.crc32`.

The pipeline records selected, offset-corrected source PCM before processing,
the retained interval after silence trimming, and the final rendered output.
Logs label their scopes separately. Trimming or other processing cannot hide a
raw-read mismatch, and missing coverage remains explicit. See
[silence trimming](SILENCE_TRIMMING.md).

Fixed regression vectors in `tests/fixtures/pcm_checksums.json` cover empty input,
silence, asymmetric zero channels, signed extrema, byte patterns, and several
block sizes. AccurateRip vectors are documented in
[the fixture directory](../tests/fixtures/accuraterip/README.md).

## Historical context stays unknown

The original `CDData` schema does not record the checksum's extraction-run ID,
program version, zero-sample policy, read offset, exact sample coverage, gap
choice or processing history. Complete TOC metadata and today's profile cannot
recover those historical facts. Imported results therefore have EAC origin and
Copy/Test purpose, but unknown policy and null coverage/run ID.

`compare_checksums` only returns a match or mismatch for equal known definitions,
the same disc/track and equal coverage, with confirmed presence. It otherwise
returns `not-comparable`. It does not create an AccurateRip/CTDB verification
result or upgrade imported history to a newly verified rip. Later imported or measured
information can establish context through the native model; unknown context never
requires keeping an opaque legacy payload.

## AccurateRip calculations and native results

The streaming accumulator treats each signed stereo pair as an unsigned
little-endian 32-bit word. With one-based track position `i`, v1 adds
the low 32 bits of `word * i`; v2 adds both 32-bit halves. Both sums wrap to
32 bits. Zero-valued samples retain their positions and weights.

The first audio track includes weight 2940, skipping 2939 frames. The last
audio track excludes 2940 final frames. Flags use the entire audio TOC even
when only one track is selected. Gap policy changes the output file range,
while AccurateRip uses the INDEX 01-to-TOC-end track span.

The native algorithms are `accuraterip-v1` and `accuraterip-v2`, with purpose
`verification`. Their coverage is the actual trimmed checksum window in
disc-relative frames. The TOC fingerprint and track number establish the
track weight origin. Read correction and run identity are retained. A
complete calculated zero has `presence = recorded`. Missing frames inside the
window prevent creation of a usable native result; missing frames outside it
remain separately reported as incomplete output coverage.

Database matching accepts any complete checksum, including zero, when a matching
record has positive confidence. It scans all records and keeps the largest
reported matching confidence per version without adding duplicate counts. A
zero-count, zero-CRC record is a placeholder. Unconfirmed matches cannot establish
verification or hide later confirmed matches. This deliberately replaces EAC's
zero sentinel and first-match behavior with explicit native states, without a
compatibility switch.

These choices are consistent with inspecting all records and allowing zero in
ordinary matching in [CUETools' implementation](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs#L28-L39).
OpenAudioCopy does not adopt CUETools' confidence summation. Automatic offset
detection remains unimplemented and must exclude zero checksums when
choosing an offset, following the distinction in
[CUETools' shifted-match path](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs#L1097-L1117).
