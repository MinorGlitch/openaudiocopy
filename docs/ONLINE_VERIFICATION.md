# Drive offsets and online verification

The application can retrieve AccurateRip disc records and published drive offsets,
calibrate a drive from audio, and apply its saved correction during extraction.
Physical-drive validation remains deferred. Network retrieval is read-only;
submissions and cross-pressing verification are separate work.
[CTDB verification](CTDB.md) now shares this HTTP/cache infrastructure and supplies
independent whole-disc verification through the existing extraction stream.

## Module boundaries

| Owner | Responsibility |
| --- | --- |
| `core/verification/accuraterip` | Disc identity, binary disc decoding, checksums, candidate selection, immutable snapshots and matching. No networking or Qt. |
| `external/http.py`, `dns.py` | HTTP bytes, total deadlines, cancellation, response-size validation and bounded OS name resolution. |
| `external/cache.py`, `resources.py` | Disposable response caching and explicit online, refresh or offline policy. No audio or metadata model. |
| `external/accuraterip` | AccurateRip endpoints, drive-record decoding, provider-specific limits, cache lifetimes and lookup outcomes. |
| `application/calibration.py`, `offsets.py`, `extraction.py` | Coordinate drives, provider queries and native records. Obtain verification results before entering the extraction engine. |
| `devices/offsets` | Drive/firmware identity binding, correction source, calibration agreement rules and atomic native CFG persistence. |
| `ui/workflows/drive_offset.py`, `engine_extraction.py` | Worker lifecycle, review/save, cancellation and presentation. |

Future metadata, cover-art or verification providers can share `HttpTransport`,
`ResourceClient` and `ResponseCache`. They own their endpoints, decoding, domain
records and caching policy. They do not implement an AccurateRip-shaped universal
provider interface. Inject the transport to test a provider without network access.
Application workflows coordinate providers; the extraction engine receives an
immutable `AccurateRipSnapshot`, never an HTTP client. No HTTP access occurs while
holding an extraction session open.

## Retrieval and cache rules

Production AccurateRip endpoints use HTTPS under
`https://www.accuraterip.com/accuraterip/`. Requests have a 15-second total deadline
and at most five seconds of network inactivity. The transport closes connections
on cancellation, rejects redirects and compressed responses, and checks declared
and actual lengths. Disc records are bounded to 16 MiB; the drive-offset file to
2 MiB. A complete HTTP 200 with the wrong disc, malformed records or no matching
block is invalid, not an absent disc. Only HTTP 404 establishes service absence.
Rate limits and other HTTP failures are unavailable, never mismatches.

System DNS calls cannot be interrupted portably. A bounded resolver admits at most
four daemon workers. Request cancellation discards late answers without joining
an OS resolver thread. Saturation is an explicit transport failure. The private
HTTP event loop retains the platform's normal socket implementation and changes
only DNS scheduling; it does not alter the application's event-loop policy.

The shared cache is `cache/responses.sqlite3`, separate from the music library.
Entries use a provider/version namespace and exact URL, timestamp and SHA-256.
Provider decoding runs before caching and again when loading. Invalid downloads
cannot replace a good entry. Successful disc responses live for one day; drive
responses for seven days; absence for at most one hour. Offline mode may use an
expired entry and labels it explicitly. An online failure never silently falls
back to stale verification records. Manual offset lookup refreshes the published file unless
offline is selected. Cache failure does not block an otherwise valid online result.
Retained bodies are bounded to 64 MiB and 512 entries; SQLite reuses freed pages.

Each extraction retrieves one snapshot before reading. A selected local `.bin`
response takes precedence. Hardware extraction defaults to online lookup;
virtual-disc extraction defaults to cache-only operation. Uncheck online lookup
for offline operation. Missing or unusable data reports **Unavailable**; a service
404 reports **Absent**; covered audio with confirmed unequal checksums reports
**Mismatched**. Missing checksum-window audio remains **Incomplete**, even when
the lookup is absent or unavailable. Disabled verification remains **Not run**.
The source digest and retrieval detail are retained in the job result/manifest.

## Offset determination

Published records are 69 bytes. Decode a signed little-endian 16-bit correction,
a bounded 33-byte drive name and the confidence byte at offset 35. Only exact
vendor/model matches after whitespace/case and the documented `vendor - product`
separator normalization qualify. No substring matching, vendor guessing or model
truncation. Conflicting rows are rejected. A published correction is labelled
**published lookup**, not a measurement of the connected drive.

Audio calibration reads a complete stereo window around track sector 450, searches
-1763 through +1763 sample frames, and computes the offset CRC from 588 little-endian
stereo words with weights 1 through 588 modulo 2^32. Positive correction reads later
source samples, using the same sign as the extraction pipeline. Rolling sums
calculate every candidate without repeatedly scanning the entire window.

Each AccurateRip block of a disc's response holds one pressing, and each pressing's
record matches the disc's audio at its own shift. A disc pressed several times
therefore matches at several offsets, consistently on every track, and nothing on
the disc shows which pressing it is. A track supplies the shifts at which its
records with a nonzero offset checksum match; a window that repeats, such as a
steady tone, matches one record at many shifts and supplies none. The disc's
offsets are those at which at least six distinct tracks match. Silent or repeating
windows, conflicts and insufficient tracks leave none, which is inconclusive.
Numeric zero remains valid for ordinary full-track AccurateRip verification, but
supplies no offset-search result. Calibration windows cannot include padding or
leave the known track range. Configured secure reading is reused when supported;
otherwise the result is database corroboration, not a claim of independently
acquired rereads. A track the secure reader delivers with suspicious positions
supplies no offset candidate.

One disc confirms a published correction when the correction is one of its offsets.
A disc whose offsets do not include it is refused when more than six drives confirmed
the correction in AccurateRip, or when the number of confirmations was not saved with
it; a correction fewer drives confirmed leaves the offset to three key discs. Every
record with a nonzero offset checksum takes part, whatever its confidence. This
follows EAC's AccurateRip key disc configuration, which also lets the drive's
published offset choose among a track's several matches. Without a usable published
correction, three distinct disc identities and TOCs are required, and their offsets
must have exactly one value in common; until then the result lists the values still
possible. EAC accepts only discs with one match per track in that case; OAC also
accepts discs pressed several times and settles them across the three discs.
Re-inserting or querying the same disc does not add another calibration result. Use unrelated albums;
distinct TOCs alone cannot prove independent mastering. This is empirical
calibration, not a guarantee about all pressings. Conflicting calibration results
never overwrite a correction. Pressing-related matches must not silently retune the
drive during extraction.

## Native persistence and UI

Use **Configure AccurateRip** in the Help menu, or **Configure drive offset** in
Drive Options; opened from Drive Options, its Save also updates the read offset
shown there, so Drive Options' OK does not save an older value over it. Lookup and calibration stage results for review. A lookup that
leaves the drive's own manual, calibrated or test-CD correction in place says
whether the published value agrees with it.

**Detect read sample offset correction...** in Drive Options → Offset / Speed is
EAC's one-pass detection, in the **Detect Read Sample Offset** window (EAC titles it **Analyzing**). It reads two sectors
before the disc's start and up to three past its end, as EAC does, and shows
**Overread** as "Lead In & Lead Out", "Only Lead In", "Only Lead Out" or "None".
**Found CD** is EAC's offset test CD, measured as described in
[CD copying and calibration](CD_COPYING_AND_CALIBRATION.md), or a CD
AccurateRip knows, named by its album; otherwise "No CD Found". EAC instead
recognises certain CDs from a list of its own, which OAC does not carry. **Sample Offset** is the CD's offset: for an AccurateRip CD, its
only offset, or the drive's settled one among several pressings. **Apply**, as
in EAC, sets the read offset and ticks **Overread into Lead-In and Lead-Out**
when the drive reads the edge that offset moves toward (the lead-in for a
negative offset, the lead-out for a positive one); **OK** in Drive Options
saves it. An AccurateRip CD's offset is saved as "detected from one CD", with
the disc kept toward the three calibration needs; the offset test CD's as
"offset test CD". For an offset test CD OAC burned on this drive with no write
offset, the value is the combined read/write offset instead: the window says
so, shows the drive's read offset from evidence (calibrated, detected from a
CD, or else AccurateRip's published value; a typed one only when there is no
evidence) and the write offset worked out from it. Apply fills the combined offset, the write offset
and that read offset, so a typed read offset cannot leave the two out of step
(see [CD copying and calibration](CD_COPYING_AND_CALIBRATION.md)). As EAC's note advises,
the detection can be run several times; the window lists this Drive Options
window's earlier results. Save retains the
correction or partial multi-disc calibration results. Cancel preserves the previous record.
Manual entry is explicit and labelled. Lookup cannot replace a manual correction;
a published conflict with saved calibration results is rejected. A changed published
correction updates its value and source together, without a temporary invalid state.

Native `drive-offsets/<identity-hash>.cfg` contains format 1, full identity, effective
correction/origin, published correction/source digest and up to ten distinct disc
calibration sections. Each calibration has disc ID, TOC digest, response digest,
correction and track numbers. No PCM or vendor-format payload is retained here.
Records have a 32 KiB limit, strict fields and consistency validation, and atomic
replacement. Unknown firmware or identity mismatch prevents assignment. Firmware,
transport and environment changes require a newly matched record.

Hardware plans consume this per-drive correction directly. Global profile offsets
remain for virtual sources; hardware settings display their effective value as
read-only. An unconfigured drive explicitly uses zero correction and says so in
the plan and result. A corrupt saved record blocks extraction until repaired rather
than silently substituting a different offset. Offset configuration never changes
cache freshness, the use of C2 or the selected recovery strategy.

## Validation and references

Tests cover signed extrema, sector boundaries, literal scalar checksum expectations,
exact extracted PCM across block sizes, record order/conflicts, identity changes,
atomic save failure, local HTTP faults, cache expiry/isolation and cancellation.
Qt tests cover staged settings and actual
per-drive plan selection. Live retrieval of the published drive table was checked;
repeatable tests use synthetic responses and a loopback HTTP server.

Behavioral references, not imported implementation:

- [CUETools CRC450](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs#L166-L174).
- [AccurateRip drive offsets and model/firmware exceptions](https://www.accuraterip.com/driveoffsets.htm).
- [HTTPX streaming](https://www.python-httpx.org/async/) and
  [timeouts](https://www.python-httpx.org/advanced/timeouts/).
- [Python event loops](https://docs.python.org/3.14/library/asyncio-eventloop.html)
  and [runner shutdown](https://docs.python.org/3.14/library/asyncio-runner.html).
