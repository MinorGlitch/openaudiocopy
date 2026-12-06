# Drive detection and saved settings

Drive features are detected in a cancellable worker, saved per drive, and applied
directly when that drive is loaded. There is no qualification catalog or approval
list. Choose **EAC → Load Audio CD → Drive features**, or use **Detect Read
Features** in Drive Options. Detection reads an audio CD, so without one it says
so. The window starts detecting as it opens, as EAC's does.

## Every Drive Options value belongs to one drive

As in EAC, each drive keeps its own Drive Options. Besides its detection, read
offset, gap settings and writer offset, a drive's own read mode, Accurate Stream
choice (before detection), spin-up, offset mode and combined offset, overread,
speed selection, speed reduction, AccurateRip use, eject mode and the Writer
page's CD-Text and UPC/ISRC boxes are saved in `drive-settings/<identity>.cfg`
(`devices/drive_settings.py`). A drive without its own values uses the general
values, which Drive Options edits only when no drive is selected.

Drive Options belongs to the drive selected in the main window, whatever disc
is in it. OAC reads the drive's identity (model, firmware and connection) with
the background disc check, which needs no disc, so an empty drive, a blank
CD-R or a DVD shows and saves the same drive's values as an audio CD does. Its
read offset, gap settings, writer offset, Create Offset Test CD and Detect
Write Features work without an audio CD; Configure drive offset looks up or
takes a typed offset without one, and calibrates once an audio CD is in. Only
the loaded audio CD's layout and metadata belong to the disc. The virtual
workspace keeps its own folder. `ui/drive_options.py` gathers a drive's
records for the sheet, and `ui/settings/drive_sheet.py` shows and saves them.

Opened from Drive Options, **Apply** in Detect Read Features fills the open sheet
in instead of saving: it selects Secure mode, sets Accurate Stream and cache
handling as detected, lists the drive's speeds and, when detection could test it,
sets **Overread into Lead-In and Lead-Out**. C2 stays as the user left it. The
detection is saved with the sheet's OK; Cancel discards it. Before any detection,
only Accurate Stream can be chosen: bypassing the cache needs the cache size
detection measures, and C2 is offered once detection finds the drive returns it.
As in EAC, ticking C2 ticks Accurate Stream, and unticking Accurate Stream unticks
C2.

**Overread** is tested as EAC tests it: a 20-sector read from two sectors before
the start of the disc and a 5-sector read three sectors into the lead-out, at
each edge that has audio next to it. A drive that reads every tested edge can
overread; a refusal at either edge means it cannot; a disc with no audio next to
either edge leaves the result undetermined. Results saved before this test show
it as not tested. EAC's separate **Examine C2
Feature** has no counterpart: it scans a damaged disc for C2 flags, and
detection here already reports whether the drive returns them.

Detection, persistence and execution have separate owners:

| Module | Responsibility |
| --- | --- |
| `devices/hardware/detection/model.py` | Findings, inconclusive results and explicit user choices |
| `detection/io.py` | Read/time budgets and experiments through a locked hardware session |
| `detection/cache.py` | Cache-hit discrimination and displacement experiments |
| `detection/speeds.py` | The read rates the drive can be set to |
| `detection/stream.py` | Accurate-stream overlap comparisons |
| `detection/c2.py` | Whether the drive returns C2 error pointers |
| `detection/run.py` | Stage ordering, cancellation and media lifetime |
| `detection/store.py` | Strict native CFG encoding and atomic persistence |
| `detection/strategy.py` | Results and choices become cache rules and secure-reader settings |
| `ui/workflows/drive_features.py` | Compact detection results and Apply/Cancel |
| `ui/workflows/drive_feature_details.py` | Detailed findings and the three feature boxes |

Detection follows EAC's: it reports whether the drive positions reads
accurately, whether it caches audio and whether it returns C2 error pointers.
It runs one cache test, in the drive's automatic speed mode, and does not judge
how well the C2 pointers mark errors.

The detector first requests Automatic speed, so a previous low-speed request
cannot silently constrain the tests. It then finds the drive's selectable rates:
it requests every whole multiple of the CD rate from 1× up to the rate reported
in Automatic mode, lowest first, and keeps each rate the drive reports back and
confirms when that rate is requested directly. A drive answers a rate it does
not have with a neighbouring one, so requests one multiple apart reach each of
its rates whichever way it rounds. The list is saved as `selectable_speeds`,
shown in the detailed results and offered in **Drive Options → Offset / Speed →
Speed selection**. Probing issues at most 96 commands within 15 seconds; when a
limit ends it, the list holds the lowest rates and says that it is incomplete.
The drive is then returned to Automatic for the read tests, and the configured
automatic or numeric request
is restored on completion and cancellation. Without speed control the list is
unknown and the tests run at the drive's current speed.
All reads use the existing range, exact-length, identity and media checks. Timings include only the native audio operation, excluding discovery and
TOC checks. One run is bounded by a 600-second overall deadline, 12,000 commands
and 500,000 sectors. The limits are checked before each command, so a command
already issued can finish after the deadline. Synchronous OS calls still have
their documented cancellation limits. Cancellation or media replacement aborts the run and leaves saved data
unchanged.

The worker reports the current test, elapsed time and read count during each
stage. The wizard keeps that progress and its Stop button enabled while drive
settings are locked. Cancellation waits for the current native command to return.

Detection first chooses its test positions, with up to 120 seconds of its
own so that a damaged disc does not use up the tests' time. It then tests
whether the drive returns C2 pointers, how its audio cache is cleared, and
sample positioning. The cache test has up to 180 seconds and the other checks
up to 60 seconds, within the overall ten-minute limit. A limit leaves an
unfinished check inconclusive; it never supplies missing command support or a
measured cache result.

When both local cache-clearing windows fail on a cold session, a drive timeout
or a current unrecovered medium read error can trigger a distant clearing
window. The next attempt must transfer the full measured displacement before
the target read. Deferred medium errors describe earlier commands. If every
nearby window returns them at two different packet sizes, the planner tries a
distant window with reduced packets. This changes the next read location without
attributing damage to a sector. Generic failures and failed media checks retain
the local packet-size fallback.

## What results mean

Cache detection compares immediate repeats against reads after progressively
larger displacement windows. It requires distinct fast/slow populations at three
audio positions, one in each third of the largest contiguous audio region.
Selection starts at the usual inner, middle and outer positions. A position is
accepted when the 640 sectors on either side of it read without error, and the
position itself does in the tested format: the reads that clear the cache land
in that range, and one readable sector says little on a damaged disc. When the
drive returns C2 pointers, the surroundings are read with them, and a position
with a C2 error around it is passed over as well: a failing passage can read
without an error once and fail during the tests. The
surroundings are read once per position with the advertised command
size; until one read has succeeded, a refused size is halved, because a
transport can advertise more than it delivers. If a read fails or reports a C2
error, selection tries
a bounded set of quarter, half and three-quarter positions within
that third. When every readable position of a third has C2 errors around it,
the first of them is used, so that pointers set on sound audio do not leave the
drive untestable. This permits testing a scratched disc without requiring a readable
final track. The positions for reads with and without C2 pointers are selected
separately and remain fixed for the entire run. A later failed trial
does not select a replacement location or skip a required cache-clearing read.
Cancellation, media changes and exhausted budgets stop the search.

Detection first tries the advertised packet size, up to 64 sectors, at the fixed
probe locations. If fewer than two locations return a complete packet, it tries
smaller sizes by bisection. When the drive returns C2 pointers, the size must
also be delivered with them, because the one cache rule serves reads of both
kinds. A size below
five sectors leaves the guarded accurate-stream comparison inconclusive. These
probe reads supply no votes to extraction.

Each position and displacement direction has its own timing threshold; cached
USB commands need not finish within 3 ms. Detection explicitly tests windows
before and after the target wherever the full experiment fits, and requires both
directions across the fixed test positions. This cannot be inferred from nearest-
window probes: a one-sector target may choose a following window while a larger
extraction request chooses a preceding window and triggers different read-ahead.
Calibration, repeated trials and resident-window preconditioning retain the same
directed test set, including reset sweeps. Runtime extraction continues to choose
the nearest safe window. A passing cold-scan extent is doubled, then
the actual enlarged runtime rule is tested after preloading one, half and all
but one of its displacement sectors before acquiring the target last. This
covers FIFO caches where hits do not refresh insertion age and a cold scan alone
would overstate eviction. Every adverse-state target must require a new read
after displacement. An unavailable safe enlarged window leaves no automatic rule.
The resulting rule records empirical
eviction and read-ahead bounds for the tested disc. It does not
claim to measure the physical cache's exact capacity.

Reading never clears with fewer than 512 sectors. A measured eviction bound
below this floor is raised to 512 when the reading strategy is built, and a
strategy note reports it. EAC clears with a fixed 500 sectors; 512 is the cache
test's result just above that. A small bound rests on a few timing comparisons
from one disc. If it is too small, a cached answer counts as a second read; if
it is too large, reading only takes longer. The saved result keeps the measured
bound. A disc
that cannot hold a 512-sector window beside a read has no usable clearing
window under such a rule.

The cache is tested once, in Automatic mode, as EAC tests it. Reading may use
any rate the drive confirmed, and reads with C2 pointers clear the cache by the
same rule. Two things are therefore taken on trust: that the drive holds no
more audio at a lower rate than at the tested one, and that it does not keep a
separate cache for reads with C2 pointers. The 512-sector minimum is the
margin for both.

Reset sweeps scale with the candidate extent instead of repeatedly reading the
largest supported window. An interrupted cache-clearing test preserves a caching
result already measured at all three positions, but supplies no executable rule.

Each cache test keeps the read times it compared. For every stage, displacement
extent, read-ahead margin, direction and position it records the reads taken
after displacement, the immediate repeats, the threshold and whether the
comparison passed. The resident-window stage also records the target read that
follows its reset and partial preload. A comparison stops at its first failure,
so a rejected candidate holds only the reads taken up to that point. One test
holds at most 504 records.

Slow or noisy repeats do **not** establish that a drive is uncached. The detector
reports inconclusive when it cannot distinguish cache behavior, and the saved
result then has no cache rule. That does not block secure extraction.
Reading assumes that the drive caches and clears with 512 sectors and
no read-ahead margin. This rule is an assumption. The strategy
notes and the report label it, and it is never written into the detection
result. It applies only to an inconclusive cache result without an
adapter guarantee. When caching was observed but no tested window cleared it,
the assumed window
could be smaller than the drive needs, so secure extraction still requires
another detection, or the user unticking "Drive caches audio data". The alignment comparison
is not run with the assumed rule: it needs acquisitions that are known to be
independent, and an unverified clearing window could let cached data confirm
itself.
Short audio regions, insufficient safe displacement space, read failures and
exhausted budgets also remain explicit. A disc on which no test window fits
both before and after the test positions is reported as such, not as ambiguous
timing.

Accurate-stream detection compares distinctive audio overlap across varied read
starts and independent acquisitions. At three positions a five-sector read is
compared with six more that begin a sector earlier, at the same sector or a
sector later; its middle sector is looked for in each, so a shift of up to 588
frames between two reads is seen. Exact Audio Copy reads one place sixteen
times with 27-sector reads, and any shift it sees clears accurate stream, as
the first one does here. A
confirmed shift disables the accurate-stream assumption. Silence, repeated
patterns, damage and unavailable independent acquisitions leave the result
inconclusive.

Each comparison read follows reads elsewhere that clear the cache by the
measured rule. When the cache test could not tell cached reads from disc
reads, as on a drive that does not cache audio, the 512-sector window that
reading then assumes is read instead, and the finding says so. Exact Audio
Copy also reads elsewhere between its comparison reads without measuring a
cache. A cache that was seen but that no tested window cleared leaves the
result inconclusive, since its repeats would show no shift. A shift can only
come from the drive: a cached repeat returns the same audio at the same
place.

As in EAC, where only an observed shift clears the box, an inconclusive result
leaves the box ticked, unless the source
adapter says the drive has no accurate stream. The extraction log reports the
setting. With the box unticked the secure reader synchronises every read to
the audio before it, as described under
[drives without accurate stream](SECURE_EXTRACTION.md#drives-without-accurate-stream);
that costs larger commands, uses no C2 and does not read a failed block sector
by sector.
Alignment probes use interior audio positions, avoiding the intro silence and
end fades that often make disc-edge samples unsuitable for comparison.

**C2 Error Info** is Yes when three reads returned complete audio with C2
pointer data, and No when the read path rejected the command. As in EAC, this
says that the drive returns the pointers. It does not say that they mark every
error, and detection makes no such test.

Using the pointers is the user's choice, off until chosen: the box **Drive is
capable of retrieving C2 error information**, offered once detection found
that the drive returns them. EAC's own Apply ticks it by itself in that case;
here it stays off, because pointers that miss errors are common. Without
accurate stream C2 is not used at all, as in EAC. With
it, one fresh read with complete unflagged C2 data that continues the
preceding audio delivers a block without a second read; pointers that miss
errors then deliver wrong audio as clean, which only AccurateRip, CTDB or Test
and Copy can show. Without it, a block needs two identical fresh reads. C2
flags and other read problems
start rereading, where flagged reads leave a frame's vote while at least six
unflagged reads remain. Neither way guarantees correctness; database
verification remains a separate result.

The compact report gives `c2_support`. Cache timings remain in the evidence;
the user's choices remain in settings. The report's `strategy` section shows
the cache rule that
reading receives, its origin (`measured`, `user_choice` or `assumed`), whether
C2 is used and the strategy notes.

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
The shared decoder retains the four byte-warning bits in one mask per stereo
frame and normalizes their byte order with PCM.

## Saved format and application

Records live in `drive-capabilities/<identity-hash>.cfg` beside `current.cfg`.
The identity is the drive's model, its firmware revision, the versioned read
transport and how the drive is connected: the USB bridge's vendor and product
ID, the bus of an internal controller, the Windows storage bus type or the
macOS physical interconnect. A change to any of these prevents reuse. The
port, the device path the system assigned and the operating-system build are
not part of it, so a drive keeps its results after it is plugged in again or
the system is updated, and two identical drives share them. The same identity
keys saved read offsets, gap settings and writer offsets.
Missing complete identity permits inspection but prevents assigning a saved
record. Files contain no recorded audio.

Sections are `identity`, `detection`, `cache`, `accurate_stream`, `c2_support`,
`cache.timings`, `selectable_speeds` and `settings`; a usable cache result adds
`cache.rule`.
Findings contain outcome, reason and observation count. The timing section holds
the cache test's compared read times and is present even when empty. A record
is limited to 1 MiB, which a complete set of cache timings fits.
`selectable_speeds` holds the rates the drive confirmed and a note when
probing ended early, or nothing when the speed could not be set or read back.
The rule contains method, displacement sectors, read-ahead margin and maximum
command size.

Settings hold the three feature boxes. Accurate stream and caching are saved
only when the user changed them, so that a later detection with another result
is followed; whether C2 pointers are used is always saved. The detector version, completion
time and source-disc fingerprint accompany the results.

Reading rejects unknown fields, malformed or oversized records, invalid bounds,
inconsistent results and old detector versions. Records of an earlier detector
version require detection again. Invalid saved records are ignored
when loading the drive, keeping the disc available without enabling secure reads
from an obsolete result. Saving writes and synchronizes
a temporary file, then replaces the destination atomically. A failed save
preserves the previous record. Rerunning detection does not overwrite settings
until Apply. CFG profiles imported from EAC cannot manufacture measured results.

The detection window presents Caching, Accurate Stream and
C2 Error Info as three boxed results, with an Information section below.
Unknown results remain explicitly inconclusive, even when a controlled source
supplies guaranteed capabilities. Detect starts a new test; saved results can be
reviewed or tested again. Details
opens the full findings and EAC's three feature boxes: **Drive has 'Accurate
Stream' feature**, **Drive caches audio data** and **Drive is capable of
retrieving C2 error information**. Detection fills in the first two and the
user may change any of them, here or in Drive Options → Extraction Method once
the drive has a saved detection. A caching box ticked against a "no cache"
result clears with the assumed 512 sectors; unticked, nothing is cleared. Its
OK button only stages choices;
the main window's Apply saves them, and Cancel discards them.

`configure(drive, record)` derives the secure reader's settings directly.
Hardware jobs use them instead of global profile feature flags. Recovery quality,
offset correction, gap handling, checksums and AccurateRip retain their existing
owners. Headless callers can use the same detector, store and configuration
functions without Qt.

Controlled adapters may supply declared read features separately from measured
results. The virtual backend uses this for its guaranteed sample addressing, C2
payloads and native cache handling. The user's choices and conclusive findings
take precedence; an inconclusive result falls back to those declarations.
A drive with a declared C2 guarantee reads with C2 until a record is saved, and
its detection window starts with the C2 choice ticked.
Declarations survive a settings change but are never written as detection facts.
Native OS adapters supply no such declarations and retain conservative defaults.

## References and verification

[EAC's feature-detection description](https://www.exactaudiocopy.org/automatic-feature-detection-technology/)
distinguishes audio caching from a drive's advertised cache.
[libcdio-paranoia's cache experiments](https://github.com/libcdio/libcdio-paranoia/blob/master/src/cachetest.c)
motivate seek-time discrimination.
[Apple's readCD API](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMedia.h#L236-L244)
defines the selected-area address unit.
[Microsoft's track modes](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddcdrm/ne-ntddcdrm-_track_mode_type)
and the Windows SDK define raw C2 framing; the
[libcdio C2 option documentation](https://docs.rs/libcdio-rs/latest/libcdio_rs/mmc/enum.C2Option.html)
describes block-error/pointer ordering.

Deterministic tests cover cached faults, read-ahead, ambiguous timing, shifted and
silent audio, returned and rejected C2, the user's C2 choice,
the eviction floor, the assumed cache rule, saved cache timings, cancellation,
media replacement, CFG round trips, failed saves and UI staging. A detected,
saved and reloaded strategy feeds exact PCM and fixed
AccurateRip expectations through the extraction pipeline. Native API emulators
verify addressed audio and C2 pointers, including nonzero macOS C2 LBAs.

An initial macOS USB-drive check exercised real cache detection and
accurate-stream comparison, and a Linux run on the same drive found its speed
list and chose test positions on a damaged disc. The single cache test in its
present form has not been run on hardware. Broader hardware coverage and Windows runtime checks
are still outstanding. EAC reports caching, accurate stream and C2 support as
separate results, and its positive cache result does not establish an eviction
rule. OAC keeps the additional eviction tests before using a measured rule for
independent reads.

During extraction, when every available nearby clearing window has timed out
and no known readable window fits, the planner can try another legal audio
window farther away. It still completes the full measured displacement before
issuing the target command.
