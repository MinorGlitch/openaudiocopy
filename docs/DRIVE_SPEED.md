# Drive-speed control

The existing Drive Options controls now configure extraction:

- **Offset / Speed → Speed selection** requests a read rate.
  **Current**, as in EAC, sends no speed command and leaves the drive at its own
  speed; when speed reduction or detection changes it, the drive returns to the
  speed it had before. **Automatic** selects the drive's optimal mode. Once **Detect Read Features**
  has run for the loaded drive, the list holds the rates that drive confirmed,
  such as 10× (1765 kB/s). Before that it holds nominal requests from 1× to
  48×, which are not a list of supported drive settings.
  MMC defines a numeric request as a minimum read rate, not a
  guaranteed maximum, so a drive answers a rate it lacks with a higher one. A
  saved request the drive does not offer stays in the list, marked as such.
  The setting is saved per drive as `drive/offset/speed_kbps`; 0 is Automatic
  and -1 is Current.
- **Drive → Spin up drive before extraction** performs bounded scratch reads
  before the first Test or Copy pass. These reads never supply output audio,
  checksums or votes.
- **Offset / Speed → Allow speed reduction during extraction** lets secure
  reading lower the rate when a block has to be reread and raise it after sustained
  clean audio. Burst extraction does not reread and therefore does
  not trigger automatic changes.

These settings apply to tracks, images, ranges, indices, catalog extraction and
Test-only jobs through the shared extraction runner. They are saved in the
ordinary native profile. The UI supplies the configured preference values through typed `SpeedSettings`.
Its default `None` request means automatic, including in sequential mode.

## Responsibilities

`core/models/drive_speed.py` distinguishes requested rates, reported current and
maximum rates, command outcomes, and warm-up observations. Rates use integer
kB/s; audio 1× uses the standard command approximation of 176 kB/s. A measured
extraction rate is a separate quantity.

`core/extraction/speed_policy.py` makes extraction-scoped decisions from typed
`ReadObservation` values. It performs no device I/O and selects no audio.
`core/extraction/drive_control.py` applies those requests, owns session preparation
and restores the configured automatic or numeric request. It uses an optional `SpeedSession` interface.
Hardware sessions forward to optional connection commands under their existing
owner, media-change and cancellation checks. No speed command creates an
acquisition identity, evicts a cache or establishes fresh audio.

The runner creates one controller for the open extraction session. It applies
the configured request and, for secure reading with automatic slowdown enabled,
confirms rates before reading: the rates feature detection found for the
drive, or, without a saved detection, every whole multiple of the CD rate up to
the current rate, lowest first, as feature detection does. Any confirmed rate
may be used; the cache is tested once and not per speed. Discovery permits at most 96
commands and stops starting commands after fifteen seconds. Rounded responses are
accepted as choices only when requesting that reported rate also confirms it.
A drive whose rates lie closer together than one multiple could keep one
unlisted. Partial discovery and individual command results remain in the
manifest, where `selectable_rates` also gives the drive's own list from feature
detection. A numeric selection the drive does not offer is answered by the
drive with a neighbouring rate, usually the next one above under MMC's
minimum-rate convention. The report
retains both the original selection and the actual rate. Cleanup reapplies
that same selection.
Sequential reading does not probe. It still applies the configured automatic or
numeric request. Automatic mode may report a rate outside the confirmed numeric
choices. The policy can still step down from that observed rate to a confirmed lower
choice. The observed rate is never added to the numeric choices. Subsequent
acceleration steps through confirmed numeric rates and may return to the selected
Automatic mode after sustained clean reading. That request remains Automatic;
its earlier measured rate is used only to place it within the current ceiling.
Numeric user selections and a ceiling lowered below that rate exclude Automatic.
Without a confirmed lower choice, adaptive changes remain unavailable.

Returning to Automatic must report an increase within the active ceiling. If
read-back is missing, unchanged or above that ceiling, the controller reselects
the previous confirmed numeric rate and stops adapting. Failure to reselect that
rate stops reading. No speed confirmation changes how the reader compares reads.

Completion, failure and cancellation restore the configured request with a live
cancellation token. A current-speed query cannot reveal the previous requested
mode, so its result is never used as a substitute for automatic mode. Removed or
replaced media still prevents cleanup commands on another disc. Numeric read-back
can confirm the request, show a different rate, or remain unchanged. An unchanged
rate alone does not prove that the drive ignored the command. Optional speed
failures leave ordinary reading usable and cannot establish fresh audio.

Lifecycle tests assert restoration of the configured request, including Automatic,
rather than the initial measured rate. They inject a rejected cleanup command
after reading to verify that successful audio is retained, the failure is reported,
the tray is released and automatic eject is withheld.

## Spin-up

Warm-up traverses a known audio interval near the first requested source position,
with at most eight reads of up to sixteen sectors (also limited by the adapter).
It wraps inside that interval on very short sources. It stops after the next
completed read at a two-second deadline, or after eight reads, with cancellable
waits between commands. A failed scratch read permits normal extraction
to proceed. Bad transfers and media changes are not ignored. Completion
means the warm-up procedure finished; it does not prove a steady spindle speed
or cache eviction. An in-flight synchronous native call can take its transport's
timeout before the next cancellation check.

## Adaptive recovery

The secure reader sends one `ReadObservation` for each block after its ordinary
reads and one after each rereading round. It holds the block's source range, the
commands issued and allowed, the rounds completed, the failed commands, the
number of the block's frames still open, and whether the block is settled: every
frame confirmed, or its rounds spent. The controller applies any change before
the reader's next command and tells the reader whether it sent a speed command.
The policy does not inspect PCM.

Each observation also says whether every read it reports was made at the
drive's current speed. The reader counts its commands and notes the count at
each speed change; an observation of reads from before that point is marked as
read at an earlier speed. In a sweep, the blocks after the one that caused a
change were read before it.

Two kinds of block report differently. A block reread together with an
earlier block of its sweep reports the state those rounds left instead of its
ordinary reads; when they settled it, that settled observation is its only
one. A block read sector by sector reports each damaged sector like a block of
its own, and finally the whole block, settled, with the frames delivered as
suspicious.

A sweep whose ordinary reads keep failing is reported before any of its blocks
is delivered. When two of its commands have failed, not counting reads lost
because the cache could not be cleared, the reader reports the whole sweep as
not settled, with the frames of the blocks whose commands failed, before it
issues the next command. The count starts again with each sweep and after each
such report, so every further report rests on two failures at the speed then
current. A single failure is often a stray one and reports nothing. When the
failures leave no command of the sweep to issue, nothing is reported: the
blocks speak for themselves on delivery. After a report the sweep is reported
once more when its reads are made, settled, with the blocks whose commands
failed since.

An observation that is not settled means the block is about to be reread, or
the sweep is about to go on. The first one for a block or sweep reduces the
rate, and so does every later round, or report of the sweep, that did not help.
Reads made at an earlier speed never reduce it: the block still counts as
troubled, and is reread or read by sector at the current speed, where
failures reduce it again. Every reduction requests the highest confirmed rate at most half the
current one, or the lowest confirmed rate when none is that low. A smaller step
rarely changes how a damaged passage reads, and Low quality has a single round
to read it in. At the lowest confirmed rate the policy requests nothing further.

Whether a round helped depends on what the reduction before it had to compare
with. The observation after the ordinary reads reports every frame open, so a
reduction made on it knows nothing about the block: its first round helps only
when it confirms the whole block. Any other round helps when it leaves fewer
open frames than the fewest seen since the reduction, counting from the
observation that triggered a reduction made after a round. When the block is
read sector by sector, the reads of its sectors were made at the rate reduced
for it: its first damaged sector shows that the reduction did not help, and
its final observation without open frames shows that it did. A reduction made
during a sweep is judged by the sweep's remaining commands: it helped when none
of them failed. Observations of reads made at an earlier speed take no part in
a judgement.

The lowest confirmed rate is a property of the drive: one whose slowest audio
rate is 10× answers every lower request with 10×, and no setting reads slower.

The policy requests only rates confirmed during preparation. No new nominal
probes run while reading. A request that the drive does not confirm stops
adaptation for the session.

After 100 sectors of contiguous blocks delivered from their ordinary reads,
read at the current speed, the policy can increase one confirmed rate level, including a return to the selected
Automatic mode, within the current ceiling. A block that needed rereading,
including one settled by rounds made ahead of it, or that reported a failed
command resets that count, as does a block read at an earlier speed or one
that does not start where the previous one ended; a later pass over the same
audio starts it again. A sweep's clean blocks therefore earn nothing after a
change made during it, and the rate never rises twice without a command
between the two changes. The first confirmed reduction in a troubled block adds 70 sectors to the
interval required after the next acceleration or the next troubled block.
Further reductions in that block leave the interval unchanged, including those
for its sectors when it is read one by one. Unconfirmed commands do not
lengthen it. A sweep reported for its failed commands counts
as one troubled block. Nine cumulative troubled blocks read at the ceiling
lower it one known level and reset the interval to 100 sectors. The observation
that lowers the ceiling also halves the rate, so the rate never stays above it.
These counters belong to the extraction session and are not saved as permanent
drive capabilities.

The decrease after two failed reads, the decrease after a round, the stepwise
acceleration and the ceiling match how EAC changes speed in secure mode. OAC
deliberately requires clean audio before accelerating, halves the rate where EAC
steps down one level, keeps the rate after a round that helped, and can go
lower than EAC, which stays within two levels of its starting speed. See
[EAC's speed changes while rereading](DRIVE_SPEED_REFERENCE.md#recovery-slowdown).

Each confirmed reduction records the observation that triggered it and the last
observation at the reduced rate. "Progress observed" means a round at that rate
helped as defined above; it does not establish that the speed change caused it.
"Insufficient observations" means reading stopped before the block or sweep
reported anything read at the reduced rate. A reduction records its trigger:
`rereading_stalled` for a block, `sweep_commands_failed` for a sweep. The
rounds allowed by the recovery quality, the vote, cache precautions and the
reporting of suspicious positions do not depend on the speed.

## Native commands and reporting

Linux uses MMC MODE SENSE(10) page 2A and SET CD SPEED through SG_IO. If Linux
denies the latter on the read handle, the backend uses CDROM_SELECT_SPEED and
checks the reported rate through the same detection and extraction paths. Windows uses
the same read-only capabilities query through its existing optional SCSI handle,
and IOCTL_CDROM_SET_SPEED on the ordinary read handle. Query permissions can
differ from setter permissions. macOS uses DKIOCCDGETSPEED and DKIOCCDSETSPEED;
that query reports current speed only. Current/max rates are not an exhaustive
supported-rate enumeration. Unsupported queries do not trigger guessed rates.
Automatic mode maps to the documented `0xffff` optimal-speed command on all
three platforms. GET PERFORMANCE write-speed descriptors are not used as a
read-speed list.

The human-readable EAC-style log retains **Extraction speed**, calculated from
measured extraction work. Requested/reported rates, changes, restoration,
warm-up results and reduction evaluations live in `manifest.json` under
`result.drive_control`. They do not replace measured throughput or create an
audio-quality claim. See the
[EAC behavior and upstream APIs](DRIVE_SPEED_REFERENCE.md).

## Offline validation and limits

The virtual drive offers 1×, 2×, 4×, 6×, 8×, 12×, 16×, 24×, 32×, 40× and 48×
and answers any other request with its next rate at or above it. **Detect Read
Features** finds that list, and **Speed selection** then offers it.
The virtual scenario menu includes **Read errors that improve at lower speed**,
**Recurring read errors at higher speeds**, **Drive rounds speed requests**,
**Drive ignores speed requests** and **Drive speed control unavailable**. Use
Secure mode with reduction enabled and Medium recovery quality or higher for
the first scenario: its fault needs 8× or less, which takes three halvings from
48×, one before each round. With reduction disabled, or at Low quality, every
read of the affected block fails and its audio is reported as suspicious.
Selecting 4× avoids its speed-dependent
fault. Recurring errors exercise separate damaged passages and clean intervals.
The rounded scenario rounds requests down instead, to 1×, 2×, 4×, 8×, 16×, 24×,
32× and 48×; the policy uses those observed rates for subsequent changes. Other scenarios also implement the ordinary speed
interface; setting a rate never clears their simulated cache. The UI, PCM readers
and frozen AccurateRip/CTDB responses use the same paths as other virtual-disc
features.

Validation exercises native ABI buffers through hardware sessions, optional
command errors, restoration, cancellation, media replacement, discarded warm-up
reads, conservative freshness, exact PCM and offline verification from saved UI
settings. A macOS USB-drive check confirmed automatic restoration and selection of three
reported rates. On Linux the same drive answered the request for every multiple
in 28 commands and 0.6 seconds: it has 10×, 16×, 20× and 24×, and returns 10×
for every lower request. The earlier nine requests had not found its 20×. Broader physical coverage, Windows/Linux runtime behavior and
the effect of slowdown on other damaged discs still need hardware testing.
