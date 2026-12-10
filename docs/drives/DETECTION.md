# Drive detection and saved settings

OAC detects drive features in a cancellable worker, saves them per drive, and
applies them directly when that drive is loaded. There is no qualification
catalog or approval list. Choose **EAC → Load Audio CD → Drive features**, or
use **Detect Read Features** in Drive Options. Detection reads an audio CD and
says so when none is in the drive. The window starts detecting as it opens, as
EAC's does.

## Every Drive Options value belongs to one drive

As in EAC, each drive keeps its own Drive Options. Besides its detection, read
offset, gap settings and writer offset, a drive keeps these values in
`drive-settings/<identity>.cfg` (`devices/drive_settings.py`): its read mode,
the Accurate Stream choice made before detection, spin-up, offset mode and
combined offset, overread, speed selection, speed reduction, AccurateRip use,
eject mode and the Writer page's CD-Text and UPC/ISRC boxes. A drive without its
own values uses the general values, which Drive Options edits only when no drive
is selected.

Drive Options belongs to the drive selected in the main window, whatever disc
is in it. OAC reads the drive's identity (model, firmware and connection) during
the background disc check, which needs no disc. An empty drive, a blank CD-R or
a DVD therefore shows and saves the same drive's values as an audio CD does. Its
read offset, gap settings, writer offset, Create Offset Test CD and Detect
Write Features work without an audio CD. Configure drive offset looks up or
takes a typed offset without one, and calibrates once an audio CD is in. Only
the loaded audio CD's layout and metadata belong to the disc. The virtual
workspace keeps its own folder. `ui/drive_options.py` gathers a drive's
records for the sheet, and `ui/settings/drive_sheet.py` shows and saves them.

When Detect Read Features is opened from Drive Options, its **Apply** fills in
the open sheet and saves nothing. It selects Secure mode, sets Accurate Stream
and cache handling as detected, lists the drive's speeds and, when detection
could test it, sets **Overread into Lead-In and Lead-Out**. C2 stays as the user
left it. The sheet's OK saves the detection, and Cancel discards it. Before any
detection, the user can choose only Accurate Stream. Bypassing the cache needs
the cache size that detection measures, and C2 is offered once detection finds
that the drive returns it. As in EAC, ticking C2 ticks Accurate Stream, and
unticking Accurate Stream unticks C2.

Detection tests **Overread** as EAC does. It reads 20 sectors starting two
sectors before the start of the disc, and 5 sectors starting two sectors before
the lead-out, which reach three sectors into it. It reads only at an edge that
has audio next to it. A drive that reads every tested edge can overread. A
refusal at either edge means it cannot. A disc with no audio next to either
edge leaves the result undetermined. Results saved before OAC had this test show
it as not tested. With vendor read commands allowed, a lead-out the drive's own
command refuses is tried again with D8; see [Read commands](READ_COMMANDS.md).

Separate modules handle detection, persistence and execution:

| Module | Responsibility |
| --- | --- |
| `devices/hardware/detection/model.py` | Findings, inconclusive results and explicit user choices |
| `detection/io.py` | Read/time budgets and experiments through a locked hardware session |
| `detection/cache.py` | Cache-hit discrimination and displacement experiments |
| `detection/speeds.py` | The read rates the drive can be set to |
| `detection/stream.py` | Accurate-stream overlap comparisons |
| `detection/c2.py` | Whether the drive returns C2 error pointers |
| `detection/c2_examination.py` | Examine C2 Feature's scan for C2 error reports |
| `detection/run.py` | Stage ordering, cancellation and media lifetime |
| `detection/store.py` | Strict native CFG encoding and atomic persistence |
| `detection/strategy.py` | Results and choices become cache rules and secure-reader settings |
| `ui/workflows/drive_features.py` | Compact detection results and Apply/Cancel |
| `ui/workflows/drive_feature_details.py` | Detailed findings and the three feature boxes |
| `ui/workflows/c2_feature.py` | The Drive C2 Feature Test window |

Like EAC's, detection reports whether the drive positions reads accurately,
whether it caches audio and whether it returns C2 error pointers. It runs one
cache test, in the drive's automatic speed mode, and does not judge how well the
C2 pointers mark errors. Examine C2 Feature looks for that on a damaged CD.

The detector first requests Automatic speed, so a previous low-speed request
cannot slow the tests. It then finds the drive's selectable rates. It requests
every whole multiple of the CD rate from 1× up to the rate reported in Automatic
mode, lowest first. It keeps each rate that the drive reports back and then
confirms when the detector requests that rate directly. A drive answers a rate
it does not have with a neighbouring one, so requests one multiple apart reach
each of its rates whichever way it rounds. Detection saves the list as
`selectable_speeds`, shows it in the detailed results and offers it in
**Drive Options → Offset / Speed → Speed selection**. Probing issues at most 96
commands within 15 seconds. When a limit ends it, the list holds the lowest
rates and says that it is incomplete. The detector then returns the drive to
Automatic for the read tests. On completion and cancellation it restores the
configured automatic or numeric request. Without speed control the list is
unknown and the tests run at the drive's current speed.
All reads use the existing range, exact-length, identity and media checks.
Timings cover only the native audio operation, without discovery and TOC checks.
One run is bounded by a 600-second overall deadline, 12,000 commands and 500,000
sectors. The detector checks the limits before each command, so a command
already issued can finish after the deadline. Synchronous OS calls still have
their documented cancellation limits. Cancellation or media replacement aborts
the run and leaves saved data unchanged.

The worker reports the current test, elapsed time and read count during each
stage. The wizard keeps that progress and its Stop button enabled while drive
settings are locked. Cancellation waits for the current native command to return.

Detection first chooses its test positions, with up to 120 seconds of its
own so that a damaged disc does not use up the tests' time. It then tests
whether the drive returns C2 pointers, how its audio cache is cleared, and
sample positioning. The cache test has up to 180 seconds and the other checks
up to 60 seconds, within the overall ten-minute limit. A limit leaves an
unfinished check inconclusive. Reaching a limit never produces a command-support
result or a measured cache result.

When both local cache-clearing windows fail on a cold session, a drive timeout
or a current unrecovered medium read error can trigger a distant clearing
window. The next attempt must transfer the full measured displacement before
the target read. Deferred medium errors describe earlier commands. If every
nearby window returns them at two different packet sizes, the planner tries a
distant window with reduced packets. This changes the next read location and
attributes no damage to any sector. Generic failures and failed media checks
keep the local packet-size fallback.

## What results mean

Cache detection compares immediate repeats against reads after progressively
larger displacement windows. It requires distinct fast and slow populations at
three audio positions, one in each third of the largest contiguous audio region.
Selection starts at the usual inner, middle and outer positions. The outer
position lies 640 sectors before the end of the audio, so its surroundings fit
inside it. On a USB DVD writer, repeated reads five sectors before the lead-out
sometimes came from the disc although the drive held the sector in its cache.
No cache rule could pass there, and the cache test ran out of time. Detection
accepts a position when the 640 sectors on either side of it read without error
and the position itself reads in the tested format. The reads that clear the
cache land in that range, and one readable sector says little on a damaged disc.
When the drive returns C2 pointers, detection reads the surroundings with them
and also passes over a position with a C2 error around it. A failing passage can
read without an error once and fail during the tests. Detection reads the
surroundings once per position with the advertised command size. Until one read
has succeeded, it halves a refused size, because a transport can advertise more
than it delivers. If a read fails or reports a C2 error, selection tries a
bounded set of quarter, half and three-quarter positions within that third.
When every readable position of a third has C2 errors around it, detection uses
the first of them, so that pointers set on sound audio do not leave the drive
untestable. A scratched disc can therefore be tested even if its final track is
unreadable. Detection selects the positions for reads with and without C2
pointers separately, and they stay fixed for the entire run. A later failed
trial does not select a replacement location or skip a required cache-clearing
read. Cancellation, media changes and exhausted budgets stop the search.

Detection first tries the advertised packet size, up to 64 sectors, at the fixed
probe locations. If fewer than two locations return a complete packet, it tries
smaller sizes by bisection. When the drive returns C2 pointers, the drive must
also deliver that size with them, because one cache rule covers reads of both
kinds. A size below five sectors leaves the guarded accurate-stream comparison
inconclusive. These probe reads supply no votes to extraction.

Each position and displacement direction has its own timing threshold. Cached
USB commands need not finish within 3 ms. The threshold is three times the
median immediate repeat, and at least 6 ms. A drive can now and then read a
sector it holds from the disc again, and one such repeat must not decide the
result. A read after clearing that takes less than 6 ms came from the cache and
fails the candidate at once. Detection explicitly tests windows
before and after the target wherever the full experiment fits, and requires both
directions across the fixed test positions. Probes of the nearest window cannot
show this. A one-sector target may choose a following window, while a larger
extraction request chooses a preceding window and triggers different read-ahead.
Calibration, repeated trials and resident-window preconditioning keep the same
directed test set, including reset sweeps. Runtime extraction still chooses the
nearest safe window. Detection doubles a passing cold-scan extent. It then tests
the enlarged runtime rule after preloading one, half and all but one of its
displacement sectors, and reads the target last. This covers FIFO caches where
hits do not refresh insertion age and a cold scan alone would overstate
eviction. Every adverse-state target must require a new read after
displacement. A reset sweep clears the cache before each preload. It ends 128
sectors from the target, the largest tested margin, whatever the candidate's
margin. A drive reads on past a command while it answers the next ones from its
cache. On a USB DVD writer, a reset ending 32 sectors from the target was
followed by a short cached preload, and about a quarter of the time the drive
had read the target by then. That target came fresh from the disc, yet it
looked like a reset that had left it cached. If no safe enlarged window is
available, detection produces no automatic rule. The resulting rule records
empirical eviction and read-ahead bounds for the tested disc. It does not claim
to measure the physical cache's exact capacity.

Reading never clears with fewer than 512 sectors. When OAC builds the reading
strategy, it raises a measured eviction bound below this floor to 512 and adds a
strategy note that reports it. EAC clears with a fixed 500 sectors. 512 is the
cache test's result just above that. A small bound rests on a few timing
comparisons from one disc. If it is too small, a cached answer counts as a
second read. If it is too large, reading only takes longer. The saved result
keeps the measured bound. A disc that cannot hold a 512-sector window beside a
read has no usable clearing window under such a rule.

Detection tests the cache once, in Automatic mode, as EAC does. Reading may use
any rate the drive confirmed, and reads with C2 pointers clear the cache by the
same rule. OAC therefore assumes two things without testing them: that the drive
holds no more audio at a lower rate than at the tested one, and that it does not
keep a separate cache for reads with C2 pointers. The 512-sector minimum is the
margin for both.

The length of a reset sweep scales with the candidate extent. An interrupted
cache-clearing test keeps a caching result already measured at all three
positions, and supplies no executable rule.

Each cache test keeps the read times it compared. For every stage, displacement
extent, read-ahead margin, direction and position it records the reads taken
after displacement, the immediate repeats, the threshold and whether the
comparison passed. The resident-window stage also records the target read that
follows its reset and partial preload. A comparison stops at its first failure,
so a rejected candidate holds only the reads taken up to that point. One test
holds at most 504 records.

Slow or noisy repeats do **not** establish that a drive is uncached. The detector
reports inconclusive when it cannot distinguish cache behavior, and the saved
result then has no cache rule. That does not block secure extraction. In that
case reading assumes that the drive caches and clears with 512 sectors and no
read-ahead margin. The strategy notes and the report label this rule as an
assumption, and OAC never writes it into the detection result. It applies only
to an inconclusive cache result without an adapter guarantee. When caching was
observed but no tested window cleared it, the assumed window could be smaller
than the drive needs. Secure extraction then requires another detection, or the
user unticking "Drive caches audio data". Detection does not run the alignment
comparison with the assumed rule. The comparison needs acquisitions that are
known to be independent, and an unverified clearing window could let cached data
confirm itself.
Detection also reports short audio regions, insufficient safe displacement
space, read failures and exhausted budgets as such. When no test window fits
both before and after the test positions, detection reports that disc as such
and does not call the result ambiguous timing.

Accurate-stream detection compares distinctive audio overlap across varied read
starts and independent acquisitions. At each of three positions, detection
compares a five-sector read with six more that begin a sector earlier, at the
same sector or a sector later. It looks for the first read's middle sector in
each, so it sees a shift of up to 588 frames between two reads. Exact Audio Copy
reads one place sixteen times with 27-sector reads, and any shift it sees clears
accurate stream, as the first one does here. A confirmed shift disables the
accurate-stream assumption. Silence, repeated patterns, damage and unavailable
independent acquisitions leave the result inconclusive.

Each comparison read follows reads elsewhere that clear the cache by the
measured rule. When the cache test could not tell cached reads from disc
reads, as on a drive that does not cache audio, detection reads the 512-sector
window that reading then assumes, and the finding says so. Exact Audio Copy also
reads elsewhere between its comparison reads without measuring a cache. A cache
that was seen but that no tested window cleared leaves the result inconclusive,
since its repeats would show no shift. A shift can only come from the drive. A
cached repeat returns the same audio at the same place.

As in EAC, where only an observed shift clears the box, an inconclusive result
leaves the box ticked, unless the source adapter says the drive has no accurate
stream. The extraction log reports the setting. With the box unticked the secure
reader synchronises every read to the audio before it, as described under
[drives without accurate stream](../extraction/SECURE_EXTRACTION.md#drives-without-accurate-stream).
That mode costs larger commands, uses no C2 and does not read a failed block
sector by sector.
Alignment probes use interior audio positions. Intro silence and end fades
often make disc-edge samples unsuitable for comparison.

**C2 Error Info** is Yes when three reads returned complete audio with C2
pointer data, and No when the read path rejected the command. As in EAC, this
says that the drive returns the pointers. It does not say that they mark every
error, and detection makes no such test.

The user chooses whether to use the pointers with the box **Drive is capable of
retrieving C2 error information**. The box is off until the user ticks it, and
OAC offers it once detection has found that the drive returns them. In that
case EAC's own Apply ticks it. OAC leaves it off, because pointers that miss
errors are common. As in EAC, reading without accurate stream does not use C2.
With the box ticked, one fresh read with complete unflagged C2 data that
continues the preceding audio delivers a block without a second read. Pointers
that miss errors then deliver wrong audio as clean, and only AccurateRip, CTDB
or Test and Copy can show it. With the box unticked, a block needs two identical
fresh reads. C2 flags and other read problems start rereading. During rereading,
flagged reads leave a frame's vote while at least six unflagged reads remain.
Neither way guarantees correctness. Database verification is a separate result.

The compact report gives `c2_support`. Cache timings stay in the evidence, and
the user's choices stay in settings. The report's `strategy` section shows the
cache rule that reading receives, its origin (`measured`, `user_choice` or
`assumed`), whether C2 is used and the strategy notes.

## Examine C2 Feature

**Drive Options → Extraction Method → Examine C2 Feature...** opens EAC's
**Drive C2 Feature Test** window, which needs a damaged CD. It reads every
audio sector with C2 pointers in groups of 24 sectors. A group counts as an
error position when one of its pointer bytes marks some, but not all, of the
eight audio bytes it covers. The scan then reads 40 other groups, so the drive's
cache no longer holds the position, and reads the position again:

- Pointers that differ on the second read end the scan with **C2 error
  information found**.
- Eight positions whose pointers stay the same end it with **Probably not C2
  capable**, because the drive then marks something other than read errors.
- A disc read to its end without either gives **NO C2 errors found on this
  CD**. A drive that refuses C2 reads gives **Can't find matching C2 read mode**.
- Cancel shows **Test canceled - Up to now NO C2 errors found**.

EAC compares only whether each sector carries a pointer, and once it has seen a
partly marked byte it counts every later group as a position. OAC compares
every pointer and judges each group on its own. The result changes no setting:
C2 stays as the user left it. The **C2 pointers on sound audio** virtual
condition gives the second result, and the damage conditions with changing
pointers give the first.

## Native C2 formats

Linux and the macOS SCSI transport request MMC READ CD with 294 pointer bytes
and respect the larger per-sector transfer size when splitting commands. The
macOS ioctl transport requests the user and error-flags areas together. Apple's
ioctl address unit is their combined size, so both offset and buffer length use
**2,646 bytes per sector** for C2 reads on that path.

Windows uses class-driver `RawWithC2`, with **2,648 bytes per sector** and the
existing **2,048-byte address unit**. Its block-error byte and pad precede the 294
pointer bytes. The adapter validates the summary and normalizes the payload to
the common PCM-plus-pointers format. Native transfer limits include these bytes.
The shared decoder keeps the four byte-warning bits in one mask per stereo
frame and normalizes their byte order with PCM.

## Saved format and application

Records are in `drive-capabilities/<identity-hash>.cfg` beside `current.cfg`.
The identity is the drive's model, its firmware revision, the versioned read
transport and how the drive is connected: the USB bridge's vendor and product
ID, the bus of an internal controller, the Windows storage bus type or the
macOS physical interconnect. A change to any of these prevents reuse. The
identity leaves out the port, the device path the system assigned and the
operating-system build. A drive therefore keeps its results after it is plugged
in again or the system is updated, and two identical drives share them. The same
identity keys saved read offsets, gap settings and writer offsets.
Without a complete identity, the user can inspect the drive, but OAC assigns no
saved record to it. Files contain no recorded audio.

Sections are `identity`, `detection`, `cache`, `accurate_stream`, `c2_support`,
`cache.timings`, `selectable_speeds` and `settings`. A usable cache result adds
`cache.rule`, an overread test adds `overread`, and a lead-out read only with
a vendor command adds `edges` with its `lead_out_method`.
Findings contain outcome, reason and observation count. The timing section holds
the cache test's compared read times and is present even when empty. A record
is limited to 1 MiB, enough for a complete set of cache timings.
`selectable_speeds` holds the rates the drive confirmed and a note when
probing ended early, or nothing when the speed could not be set or read back.
The rule contains method, displacement sectors, read-ahead margin and maximum
command size.

Settings hold the three feature boxes. OAC saves the Accurate stream and caching
boxes only when the user changed them, so that a later detection with another
result takes effect. It always saves whether C2 pointers are used. The record
also holds the detector version, completion time and source-disc fingerprint.

Reading rejects unknown fields, malformed or oversized records, invalid bounds,
inconsistent results and old detector versions. Records of an earlier detector
version require detection again. When loading the drive, OAC ignores invalid
saved records. The disc stays available, and an obsolete result enables no
secure reads. Saving writes and synchronizes a temporary file, then replaces the
destination atomically. A failed save keeps the previous record. Rerunning
detection does not overwrite settings until Apply. CFG profiles imported from
EAC never become measured results.

The detection window shows Caching, Accurate Stream and C2 Error Info as three
boxed results, with an Information section below. It shows unknown results as
inconclusive, even when a controlled source supplies guaranteed capabilities.
Detect starts a new test. The user can review saved results or test again.
Details opens the full findings and EAC's three feature boxes: **Drive has
'Accurate Stream' feature**, **Drive caches audio data** and **Drive is capable
of retrieving C2 error information**. Detection fills in the first two and the
user may change any of them, here or in Drive Options → Extraction Method once
the drive has a saved detection. If the user ticks the caching box against a
"no cache" result, reading clears with the assumed 512 sectors. With the box
unticked, reading clears nothing. Its OK button only stages choices. The main
window's Apply saves them, and Cancel discards them.

`configure(drive, record)` derives the secure reader's settings directly.
Hardware jobs take their feature settings from it and ignore global profile
feature flags. Recovery quality, offset correction, gap handling, checksums and
AccurateRip keep their existing owners. Headless callers can use the same
detector, store and configuration functions without Qt.

Controlled adapters may supply declared read features separately from measured
results. The virtual backend uses this for its guaranteed sample addressing, C2
payloads and native cache handling. The user's choices and conclusive findings
take precedence. For an inconclusive result, OAC uses those declarations.
A drive with a declared C2 guarantee reads with C2 until a record is saved, and
its detection window starts with the C2 choice ticked. Declarations survive a
settings change, and OAC never writes them as detection facts. Native OS
adapters supply no such declarations and keep conservative defaults.

## References and verification

[EAC's feature-detection description](https://www.exactaudiocopy.org/automatic-feature-detection-technology/)
distinguishes audio caching from a drive's advertised cache.
[libcdio-paranoia's cache experiments](https://github.com/libcdio/libcdio-paranoia/blob/master/src/cachetest.c)
are the basis for telling cached reads apart by seek time.
[Apple's readCD API](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMedia.h#L236-L244)
defines the selected-area address unit.
[Microsoft's track modes](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddcdrm/ne-ntddcdrm-_track_mode_type)
and the Windows SDK define raw C2 framing. The
[libcdio C2 option documentation](https://docs.rs/libcdio-rs/latest/libcdio_rs/mmc/enum.C2Option.html)
describes the order of the block-error byte and the pointers.

Deterministic tests cover cached faults, read-ahead, ambiguous timing, shifted and
silent audio, returned and rejected C2, the user's C2 choice,
the eviction floor, the assumed cache rule, saved cache timings, cancellation,
media replacement, CFG round trips, failed saves and UI staging. One test runs a
detected, saved and reloaded strategy through the extraction pipeline and checks
exact PCM and fixed AccurateRip expectations. Native API emulators verify
addressed audio and C2 pointers, including nonzero macOS C2 LBAs.

An initial macOS USB-drive check exercised real cache detection and
accurate-stream comparison. A Linux run on the same drive found its speed list
and chose test positions on a damaged disc. The single cache test in its present
form has not been run on hardware. Broader hardware coverage and Windows runtime
checks are still outstanding. EAC reports caching, accurate stream and C2
support as separate results, and its positive cache result does not establish an
eviction rule. OAC keeps its additional eviction tests and runs them before it
uses a measured rule for independent reads.

During extraction, when every available nearby clearing window has timed out
and no known readable window fits, the planner can try another legal audio
window farther away. It still completes the full measured displacement before
issuing the target command.
