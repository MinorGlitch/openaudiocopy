# CUETools DB verification

CTDB compares the complete audio program against CUETools DB records. It runs
alongside AccurateRip on the same corrected PCM stream that supplies track or
image output. Test & Copy records a separate CTDB result for each pass.
Verification never changes the audio, the drive offsets or the extraction's
success.

## Use

The extraction dialog has **Verify with CUETools DB** enabled by default.
**Look up verification results online** controls both verification services.
When it is unchecked, they use the existing response cache. **Load CTDB
data…** selects a saved verification XML response and takes precedence over
online lookup. Virtual-disc extraction defaults to offline operation. The native
preference is `verification/ctdb`.

CTDB verification needs every audio track selected. Track selection, gap
placement and image output stay independent output choices. The verifier receives
the audio before those choices split or omit samples. A partial extraction
reports Incomplete. It requests no further read and no online response.

## Ownership

| Module | Responsibility |
| --- | --- |
| `core/verification/ctdb` | Audio geometry, response decoding, bounded streaming CRC/signature calculation, coverage and matching. No HTTP, Qt or drive access. |
| `external/ctdb` | Endpoint, request parameters, response limits and lookup outcomes. Reuses `ResourceClient`, `ResponseCache` and the shared HTTP transport. |
| `application/extraction.py` | Obtains an immutable response snapshot before opening the drive session and supplies the recovery loader with the same cache policy. |
| `core/jobs` and `core/extraction/stream.py` | Feed offset-corrected program PCM to one accumulator per pass, with observed/missing coverage. |
| `outputs/report_ctdb.py` | Presents the EAC plugin's per-track confidence/difference table, preserving each original pass and keeping read agreement/output status separate. |
| `ui/workflows/engine_extraction.py` | Selects verification inputs, freezes them when starting, and displays each pass's result. |

The CTDB metadata-provider menu entry is separate and is still unavailable.
Enabling verification selects no metadata service, and OAC has no CTDB metadata
service.

## Calculation and acceptance

The audio program starts at the first audio track's INDEX 01 and ends at its
session lead-out. The program excludes HTOA and data sectors. OAC supports one
contiguous audio program, including an audio session followed by CD-Extra data.
Layouts with several audio sessions, or with data after audio in the same
session, report Unavailable. OAC does not guess a lead-out for them.

For `N` stereo frames, the zero-offset checksum range is
`[5880, (floor(N / 5880) - 1) * 5880)` relative to that program. Comparison shifts
range from -5879 to +5879 frames. The result records the corresponding
disc-relative range, response SHA-256, database entry IDs, confidence and matching
offsets. A positive comparison offset moves the range later in the corrected
stream. The configured drive correction stays the same.

A match needs the CRC-32 and every supplied verification syndrome coefficient to
match. A response supplies up to 16 coefficients, and legacy parity responses
supply eight. The signature uses GF(2^16) with polynomial `0x1100B`. The
implementation packs independent word lanes into bounded integers and retains
only boundary CRC prefixes and signature blocks. Memory use does not grow with
disc length. Verification needs no second audio read and no whole-disc PCM
buffer.

- **Verified:** at least one positive-confidence entry matches both calculations
  at a fully observed comparison window. All matching entries stay visible.
- **Mismatched:** the supported comparison windows are complete, but no entry
  matches. This result says nothing about whether the damage can be repaired.
- **Incomplete:** the selection/pass is incomplete, missing samples prevent a
  conclusive comparison, or only zero-confidence entries match.
- **Absent:** the service has no entry for the disc.
- **Unavailable:** lookup failed, the response was invalid, or the layout is
  unsupported. An unavailable service does not fail otherwise valid extraction.
- **Not run:** verification was disabled.

Observed zero samples and numeric zero checksums are valid data. Padding cannot
establish a match when it intersects the comparison window. OAC reports several
matching offsets as ambiguous, which happens often with silence. It selects none
of them as a drive correction. CTDB cannot verify samples outside its checksum
window, so a successful verification leaves missing-sample warnings in place.

The log's track table uses confirmed whole-program matches, optional published
track CRCs, and read-only recovery analysis. After reading, OAC can locate the
differences from a mismatching reference with recovery data and the existing
accumulator. This step reads no more PCM and changes no audio. Confirmed
differences report channel sample counts and track-relative CD times. A track
with no confirmed differences gains that reference's confidence. Each Test/Copy
pass keeps its own verification results. Automatic analysis takes recovery
records in confidence order and stops at 16 records or 32 MiB of declared
recovery bytes. The report states reached limits, unavailable records and
unresolved differences. [CTDB reporting](CTDB_LOG_REFERENCE.md) has the
formatting and validation rules.

## Retrieval

The adapter requests exact-TOC verification records over HTTPS from
`https://db.cue.tools/lookup2.php` with `version=3`, `ctdb=1`, `fuzzy=0` and
`metadata=none`. The `toc` parameter is the whole disc's TOC in the form
CUETools' `CDImageLayout.ToString()` writes. It lists every track's absolute
start, with a `-` before each data track, then the disc's lead-out. A CD-Extra disc is `0:20:-11483:11600`
and a disc whose first track starts at sector 300 begins with `300`. OAC derives
the audio-only geometry for checksums from the same layout and never sends it in
place of the TOC. Whether the service would also find a disc from audio-only
offsets is untested. The adapter shares the transport's deadlines, cancellation
and redirect restrictions. It limits responses to 2 MiB and validates them
before caching. An invalid refresh does not replace valid cached data. Offline
operation makes no network request. Requests contain only disc geometry, with no
PCM, metadata or personal library contents. The adapter ignores recognized CTDB
metadata elements, which the service may return even for `metadata=none`. Those
elements still count toward the total response size and element limits. Only
direct verification entries count toward the 512-entry limit. Other top-level
elements and malformed verification entries make the response invalid.

The older `db.cuetools.net` hostname failed certificate validation during
testing. OAC uses the `db.cue.tools` endpoint, whose certificate is valid, and
keeps full TLS checks. A live synthetic-disc lookup verified transport and
absence handling. Tests of positive matching use deterministic saved responses
and no physical CD.

## Checksum coverage and boundaries

[Fixed regression fixtures](../../tests/fixtures/ctdb/README.md) exercise the
verification core with no .NET, external application or network connection.
Tests cover arbitrary chunk boundaries, extreme supported comparison offsets,
pregaps, length-dependent tails, legacy signatures, missing samples, cancellation,
record order, all gap policies, track/image output, and separate Test/Copy passes.

[CTDB repair and recovery downloads](CTDB_REPAIR.md) build on this verifier.
Submissions, cross-pressing/fuzzy lookup and partial-track verification are not
implemented. Hardware validation is still deferred.

On 2026-10-27, 1,549 tests passed on macOS and Linux, and Ruff and Pyrefly
passed. The installed-wheel check verified fixed CTDB vectors in a clean
environment alongside existing extraction and encoding checks. Two
independent verifier agents added 23 passing boundary/integration probes and
reported no actionable findings. Native Windows execution was not available.

Protocol references: [CUETools Database](https://cue.tools/wiki/CUETools_Database),
[EAC plugin](https://cue.tools/wiki/CTDB_EAC_Plugin),
[client](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.CTDB/CUEToolsDB.cs),
[checksum code](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs).
