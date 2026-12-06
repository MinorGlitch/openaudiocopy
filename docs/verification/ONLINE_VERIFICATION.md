# Drive offsets and online verification

OAC retrieves AccurateRip disc records and published drive offsets, calibrates a
drive from audio, and applies the drive's saved correction during extraction.
Validation on physical drives is still deferred. Network retrieval is read-only.
Submissions and cross-pressing verification are separate work.
[CTDB verification](CTDB.md) uses the same HTTP and cache infrastructure and
verifies the whole disc independently from the same extraction stream.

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
`ResourceClient` and `ResponseCache`. Each provider owns its endpoints, decoding,
domain records and caching policy. There is no universal provider interface
modelled on AccurateRip. To test a provider without network access, inject the
transport. Application workflows coordinate providers. The extraction engine
receives an immutable `AccurateRipSnapshot` and has no HTTP client. OAC makes no
HTTP request while an extraction session is open.

## Retrieval and cache rules

Production AccurateRip endpoints use HTTPS under
`https://www.accuraterip.com/accuraterip/`. Each request has a 15-second total
deadline and allows at most five seconds of network inactivity. The transport
closes connections on cancellation, rejects redirects and compressed responses,
and checks declared and actual lengths. Disc records are limited to 16 MiB and
the drive-offset file to 2 MiB. A complete HTTP 200 response with the wrong disc,
malformed records or no matching block counts as invalid. Only HTTP 404 marks a
disc as absent from the service. Rate limits and other HTTP failures count as
unavailable, and never as mismatches.

A system DNS call cannot be interrupted portably. The bounded resolver runs at
most four daemon workers. When a request is cancelled, the resolver discards the
late answer and does not join the OS resolver thread. When all four workers are
busy, the lookup fails with a transport error. The private HTTP event loop keeps
the platform's normal socket implementation and changes only DNS scheduling. The
application's event-loop policy stays unchanged.

The shared cache is `cache/responses.sqlite3`, kept apart from the music library.
Each entry has a provider/version namespace, the exact URL, a timestamp and a
SHA-256 digest. The provider decodes a response before caching it and again when
loading it, so an invalid download cannot replace a good entry. A successful disc
response stays fresh for one day, a drive response for seven days and an absence
for at most one hour. Offline mode may use an expired entry and labels the result
as expired. An online lookup that fails never falls back to stale verification
records. Manual offset lookup refreshes the published file unless offline is
selected. A cache failure does not block an otherwise valid online result. The
cache retains at most 64 MiB of response bodies and at most 512 entries, and
SQLite reuses freed pages.

Each extraction retrieves one snapshot before it starts reading. A local `.bin`
response the user selected takes precedence. Hardware extraction looks up online
by default, and virtual-disc extraction uses only the cache by default. To work
offline, uncheck online lookup. Missing or unusable data reports **Unavailable**.
A service 404 reports **Absent**. Covered audio with confirmed unequal checksums
reports **Mismatched**. Missing audio in the checksum window stays **Incomplete**,
even when the lookup is absent or unavailable. Disabled verification stays
**Not run**. The job result and manifest keep the source digest and the retrieval
details.

## Offset determination

Each published record is 69 bytes. The decoder reads a signed little-endian
16-bit correction, a drive name of at most 33 bytes and the confidence byte at
offset 35. A record qualifies only when its vendor and model match the drive
exactly after OAC normalizes whitespace, case and the documented
`vendor - product` separator. The lookup does no substring matching, vendor
guessing or model truncation, and it rejects conflicting rows. OAC labels a
published correction **published lookup**, because the value was not measured on
the connected drive.

Audio calibration reads a complete stereo window around track sector 450 and
searches shifts from -1763 to +1763 sample frames. It computes the offset CRC from
588 little-endian stereo words with weights 1 to 588, modulo 2^32. A positive
correction reads later source samples, the same sign the extraction pipeline
uses. Rolling sums compute each candidate shift from the previous one, so the
calibration never rescans the whole window for a shift.

Each AccurateRip block of a disc's response holds one pressing, and each pressing's
record matches the disc's audio at its own shift. A disc pressed several times
therefore matches at several offsets, consistently on every track, and nothing on
the disc shows which pressing it is. A track contributes the shifts at which its
records with a nonzero offset checksum match. A window that repeats, such as a
steady tone, matches one record at many shifts and contributes no shift. The
disc's offsets are the shifts at which at least six distinct tracks match. Silent
or repeating windows, conflicts and too few tracks leave no offset, and the
result is inconclusive. A zero offset checksum is still valid for ordinary
full-track AccurateRip verification, but it gives no offset-search result.
Calibration windows never include padding and stay inside the known track range.
Calibration reuses the configured secure reading where it is supported. Otherwise
the result is corroboration from the database, and OAC does not claim it reread
the audio independently. A track the secure reader delivers with suspicious
positions contributes no offset candidate.

One disc confirms a published correction when the correction is one of the
disc's offsets. OAC refuses a disc whose offsets do not include the correction
when more than six drives confirmed the correction in AccurateRip, or when the
number of confirmations was not saved with it. When fewer drives confirmed the
correction, three key discs decide the offset. Every record with a nonzero offset
checksum takes part, whatever its confidence. This follows EAC's AccurateRip key
disc configuration, which also lets the drive's published offset choose among a
track's several matches. Without a usable published correction, calibration
needs three discs with distinct disc identities and TOCs, and their offsets must
have exactly one value in common. Until then the result lists the values still
possible. In that case EAC accepts only discs with one match per track. OAC also
accepts discs pressed several times and settles them across the three discs.
Re-inserting or querying the same disc adds no calibration result. Use unrelated
albums, because distinct TOCs alone cannot prove independent mastering. The
calibration is empirical and guarantees nothing about other pressings.
Conflicting calibration results never overwrite a correction. Matches caused by
pressings must not silently retune the drive during extraction.

## Native persistence and UI

Open the offset window with **Configure AccurateRip** in the Help menu or
**Configure drive offset** in Drive Options. When Drive Options opens it, its
Save also updates the read offset that Drive Options shows, so OK in Drive
Options does not save an older value over it. Lookup and calibration stage their
results for review. When a lookup leaves the drive's own manual, calibrated or
test-CD correction in place, the window says whether the published value agrees
with it.

**Detect read sample offset correction...** in Drive Options → Offset / Speed is
EAC's one-pass detection, in the **Detect Read Sample Offset** window. EAC titles
that window **Analyzing**. As in EAC, the detection reads two sectors before the
disc's start and up to three past its end. It shows **Overread** as "Lead In &
Lead Out", "Only Lead In", "Only Lead Out" or "None". **Found CD** is either EAC's
offset test CD, measured as described in
[CD copying and calibration](../writing/COPYING_AND_CALIBRATION.md), or a CD
AccurateRip knows, named by its album. Otherwise it shows "No CD Found". EAC
recognises certain CDs from a list of its own, and OAC does not carry that list.
**Sample Offset** is the CD's offset. For an AccurateRip CD it is the CD's only
offset, or the one the drive settled on among several pressings.

As in EAC, **Apply** sets the read offset. It also ticks **Overread into Lead-In
and Lead-Out** when the drive reads the edge that the offset moves toward. That
edge is the lead-in for a negative offset and the lead-out for a positive one.
**OK** in Drive Options saves the offset. OAC saves an AccurateRip CD's offset as
"detected from one CD" and keeps the disc as one of the three that calibration
needs. It saves the offset test CD's offset as "offset test CD".

When OAC burned the offset test CD on this drive with no write offset, the value
is the combined read/write offset, and the window says so. The window takes the
drive's read offset from the evidence: a calibrated offset, an offset detected
from a CD, or else AccurateRip's published value. It uses a typed read offset
only when there is no evidence. It also shows the write offset worked out from
that read offset. Apply fills in the combined offset, the write offset and that
read offset, so a typed read offset cannot leave the two out of step.
[CD copying and calibration](../writing/COPYING_AND_CALIBRATION.md) covers this
case.

As EAC's note advises, the user can run the detection several times. The window
lists the earlier results from the same Drive Options window. Save keeps the
correction or the partial multi-disc calibration results. Cancel keeps the
previous record. The user enters a manual correction explicitly, and OAC labels
it. A lookup cannot replace a manual correction. OAC rejects a published
correction that conflicts with saved calibration results. When the published
correction changes, OAC updates its value and source together, so the record is
never invalid in between.

The native `drive-offsets/<identity-hash>.cfg` file holds format 1, the full
identity, the effective correction and its origin, the published correction and
its source digest, and up to ten distinct disc calibration sections. Each
calibration section has the disc ID, TOC digest, response digest, correction and
track numbers. The file holds no PCM and no vendor-format payload. A record is at
most 32 KiB, has strict fields, passes consistency validation and is replaced
atomically. OAC assigns no record when the firmware is unknown or the identity
does not match. After a firmware, transport or environment change, the drive
needs a newly matched record.

Hardware extraction plans use this per-drive correction directly. Global profile
offsets still apply to virtual sources. For hardware sources, the settings show
the effective value read-only. An unconfigured drive uses zero correction, and
the plan and the result say so. A corrupt saved record blocks extraction until
someone repairs it. OAC never substitutes a different offset for it. Offset
configuration never changes cache freshness, the use of C2 or the selected
recovery strategy.

## Validation and references

Tests cover signed extrema, sector boundaries, literal scalar checksum
expectations, exact extracted PCM across block sizes, record order and conflicts,
identity changes, atomic save failure, local HTTP faults, cache expiry and
isolation, and cancellation. Qt tests cover staged settings and the actual
per-drive plan selection. Live retrieval of the published drive table was
checked. The repeatable tests use synthetic responses and a loopback HTTP server.

These references describe behaviour. OAC imports none of their code:

- [CUETools CRC450](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs#L166-L174).
- [AccurateRip drive offsets and model/firmware exceptions](https://www.accuraterip.com/driveoffsets.htm).
- [HTTPX streaming](https://www.python-httpx.org/async/) and
  [timeouts](https://www.python-httpx.org/advanced/timeouts/).
- [Python event loops](https://docs.python.org/3.14/library/asyncio-eventloop.html)
  and [runner shutdown](https://docs.python.org/3.14/library/asyncio-runner.html).
