# CUETools DB verification

CTDB compares the complete audio program against CUETools DB records. It runs
alongside AccurateRip, using the same corrected PCM stream that supplies track
or image output. Test & Copy records a separate CTDB result for each pass.
Verification does not change audio, drive offsets, or extraction success.

## Use

The extraction dialog has **Verify with CUETools DB** enabled by default.
**Look up verification results online** controls both verification services;
when unchecked, they use the existing response cache. **Load CTDB data…** selects
a saved verification XML response and takes precedence over online lookup.
Virtual-disc extraction defaults to offline operation. The native preference is
`verification/ctdb`.

Select every audio track to perform CTDB verification. Track selection, gap
placement and image output remain independent output choices: the verifier sees
audio used for verification before those choices split or omit samples. Partial extraction
reports Incomplete without requesting another read or an online response.

## Ownership

| Module | Responsibility |
| --- | --- |
| `core/verification/ctdb` | Audio geometry, response decoding, bounded streaming CRC/signature calculation, coverage and matching. No HTTP, Qt or drive access. |
| `external/ctdb` | Endpoint, request parameters, response limits and lookup outcomes. Reuses `ResourceClient`, `ResponseCache` and the shared HTTP transport. |
| `application/extraction.py` | Obtains an immutable response snapshot before opening the drive session and supplies the recovery loader with the same cache policy. |
| `core/jobs` and `core/extraction/stream.py` | Feed offset-corrected program PCM to one accumulator per pass, with observed/missing coverage. |
| `outputs/report_ctdb.py` | Presents the EAC plugin's per-track confidence/difference table, preserving each original pass and keeping read agreement/output status separate. |
| `ui/workflows/engine_extraction.py` | Selects verification inputs, freezes them when starting, and displays each pass's result. |

The CTDB metadata-provider menu entry is separate and remains unavailable.
Enabling verification does not select or implement a metadata service.

## Calculation and acceptance

The audio program starts at the first audio track's INDEX 01 and ends at its
session lead-out. HTOA and data sectors are excluded. One contiguous audio program
is supported, including an audio session followed by CD-Extra data. Layouts with
multiple audio sessions or data following audio within the same session report
Unavailable rather than guessing a lead-out.

For `N` stereo frames, the zero-offset checksum range is
`[5880, (floor(N / 5880) - 1) * 5880)` relative to that program. Comparison shifts
range from -5879 through +5879 frames. The result records the corresponding
disc-relative range, response SHA-256, database entry IDs, confidence and matching
offsets. A positive comparison offset moves the range later in the corrected
stream; it does not revise the configured drive correction.

CRC-32 must match together with every supplied verification syndrome coefficient
(up to 16; legacy parity responses supply eight). The signature uses GF(2^16)
with polynomial `0x1100B`. The implementation packs independent word lanes into
bounded integers and retains only boundary CRC prefixes and signature blocks.
Memory does not grow with disc length, and there is no second audio read or
whole-disc PCM buffer for verification.

- **Verified:** at least one positive-confidence entry matches both calculations
  at a fully observed comparison window. All matching entries remain visible.
- **Mismatched:** the supported comparison windows are complete, but no entry
  matches. This does not claim that damage can be repaired.
- **Incomplete:** the selection/pass is incomplete, missing samples prevent a
  conclusive comparison, or only zero-confidence entries match.
- **Absent:** the service has no entry for the disc.
- **Unavailable:** lookup failed, the response was invalid, or the layout is
  unsupported. An unavailable service does not fail otherwise valid extraction.
- **Not run:** verification was disabled.

Observed zero samples and numeric zero checksums are valid data. Padding cannot
establish a match when it intersects the comparison window. Multiple matching
offsets are reported as ambiguous, which commonly happens with silence; none is
selected as a drive correction. CTDB cannot verify samples outside its checksum
window, so successful verification does not erase missing-sample warnings.

The log's track table uses confirmed whole-program matches, optional published
track CRCs, and read-only recovery analysis. After reading, mismatching references
can be localized using recovery data and the existing accumulator; this performs
no additional PCM read and changes no audio. Confirmed differences report channel
sample counts and track-relative CD times. A track with no confirmed differences
gains that reference's confidence. Each Test/Copy pass keeps its own verification results.
Automatic analysis is bounded by 16 recovery records and 32 MiB of declared
recovery bytes, in confidence order. Limits, unavailable records, and unresolved
differences remain explicit. See [CTDB reporting](CTDB_LOG_REFERENCE.md) for formatting and validation rules.

## Retrieval

The adapter uses HTTPS at `https://db.cue.tools/lookup2.php`, requesting exact-TOC
verification records with `version=3`, `ctdb=1`, `fuzzy=0` and `metadata=none`.
The `toc` parameter is the whole disc's TOC as CUETools writes it
(`CDImageLayout.ToString()`): every track's absolute start, a `-` before each
data track, then the disc's lead-out. A CD-Extra disc is `0:20:-11483:11600`
and a disc whose first track starts at sector 300 begins with `300`. The
audio-only geometry used for checksums is derived from the same layout and
is never sent in its place. Whether the service would also find a disc from
audio-only offsets has not been tested against it.
It shares the transport's deadlines, cancellation and redirect restrictions.
Responses are limited to 2 MiB and validated before caching; invalid refreshes
do not replace valid cached data. Offline operation makes no network request.
Requests contain disc geometry, not PCM, metadata or personal library contents.
Recognized CTDB metadata elements are ignored even when returned for
`metadata=none`. They remain subject to the total response size and element limits;
only direct verification entries count toward the 512-entry limit. Other
top-level elements and malformed verification entries remain invalid.

The older `db.cuetools.net` hostname failed certificate validation during testing;
the certificate-valid `db.cue.tools` endpoint is used without relaxing TLS checks.
A live synthetic-disc lookup verified transport and absence handling. Positive
matching is tested with deterministic saved responses, not a physical CD.

## Checksum coverage and boundaries

[Fixed regression fixtures](../tests/fixtures/ctdb/README.md) exercise the
verification core without .NET, external applications or a network connection.
Tests cover arbitrary chunk boundaries, extreme supported comparison offsets,
pregaps, length-dependent tails, legacy signatures, missing samples, cancellation,
record order, all gap policies, track/image output, and separate Test/Copy passes.

[CTDB repair and recovery downloads](CTDB_REPAIR.md) now build on this verifier.
Submissions, cross-pressing/fuzzy lookup and partial-track verification remain
outside the implemented workflow. Hardware validation remains deferred.

Validation on 2026-10-27: 1,549 tests passed on macOS and Linux, with Ruff and
Pyrefly passing. The installed-wheel check verified fixed CTDB vectors in a
clean environment alongside existing extraction and encoding checks. Two
independent verifier agents added 23 passing boundary/integration probes and
reported no actionable findings. Native Windows execution was not available.

Protocol references: [CUETools Database](https://cue.tools/wiki/CUETools_Database),
[EAC plugin](https://cue.tools/wiki/CTDB_EAC_Plugin),
[client](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.CTDB/CUEToolsDB.cs),
[checksum code](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs).
