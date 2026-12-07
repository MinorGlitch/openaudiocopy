# Drive-speed control

These Drive Options controls configure extraction:

- **Offset / Speed → Speed selection** requests a read rate.
  **Current**, as in EAC, sends no speed command and leaves the drive at its own
  speed. When speed reduction or detection changes the speed, OAC returns the
  drive to the speed it had before. **Automatic** selects the drive's optimal
  mode. Once **Detect Read Features** has run for the loaded drive, the list
  holds the rates that drive confirmed, such as 10× (1765 kB/s). Before that it
  holds nominal requests from 1× to 48×, which the drive may not support.
  MMC defines a numeric request as a minimum read rate, so a drive answers a
  rate it lacks with a higher one. A saved request the drive does not offer
  stays in the list, marked as such.
  The setting is saved per drive as `drive/offset/speed_kbps`; 0 is Automatic
  and -1 is Current.
- **Drive → Spin up drive before extraction** performs bounded scratch reads
  before the first Test or Copy pass. These reads never supply output audio,
  checksums or votes.
- **Offset / Speed → Allow speed reduction during extraction** lets secure
  reading lower the rate when a block has to be reread and raise it after
  sustained clean audio. Burst extraction does not reread, so it makes no
  automatic changes.

These settings apply to tracks, images, ranges, indices, catalog extraction and
Test-only jobs through the shared extraction runner. OAC saves all three for
each drive with the rest of Drive Options, and a saved profile carries them as
part of its drive presets. The general values are the defaults for a drive
without its own record. The UI passes the configured preference values in a
typed `SpeedSettings`. Its default `None` request means automatic, including in
sequential mode.

## Responsibilities

`core/models/drive_speed.py` distinguishes requested rates, reported current and
maximum rates, command outcomes, and warm-up observations. Rates use integer
kB/s, and audio 1× uses the standard command approximation of 176 kB/s. A measured
extraction rate is a separate quantity.

`core/extraction/speed_policy.py` makes extraction-scoped decisions from typed
`ReadObservation` values. It performs no device I/O and selects no audio.
`core/extraction/drive_control.py` applies those requests, owns session
preparation and restores the configured automatic or numeric request. It uses an
optional `SpeedSession` interface. Hardware sessions forward to optional
connection commands under their existing owner, media-change and cancellation
checks. A speed command never creates an acquisition identity, evicts a cache or
establishes fresh audio.

The runner creates one controller for the open extraction session. The
controller applies the configured request. For secure reading with automatic
slowdown enabled, it also confirms rates before reading. It confirms the rates
that feature detection found for the drive. Without a saved detection, it
requests every whole multiple of the CD rate up to the current rate, lowest
first, as feature detection does. Reading may use any confirmed rate, although
detection tests the cache at one speed only. Discovery permits at most 96
commands and starts no command after fifteen seconds. A rounded response becomes
a choice only when a request for that reported rate confirms it.
A drive whose rates lie closer together than one multiple could keep one
unlisted. The manifest keeps partial discovery and individual command results,
and its `selectable_rates` field gives the drive's own list from feature
detection. The drive answers a numeric selection it does not offer with a
neighbouring rate, usually the next one above under MMC's minimum-rate
convention. The report keeps both the original selection and the actual rate.
Cleanup reapplies that same selection.
Sequential reading does not probe. It still applies the configured automatic or
numeric request. Automatic mode may report a rate outside the confirmed numeric
choices. The policy can still step down from that observed rate to a confirmed
lower choice. The observed rate is never added to the numeric choices. Later
acceleration steps through confirmed numeric rates and may return to the
selected Automatic mode after sustained clean reading. That request stays
Automatic. The policy uses its earlier measured rate only to place it within the
current ceiling. Numeric user selections and a ceiling lowered below that rate
exclude Automatic. Without a confirmed lower choice, the policy makes no
adaptive changes.

A return to Automatic must report an increase within the active ceiling. If
read-back is missing, unchanged or above that ceiling, the controller reselects
the previous confirmed numeric rate and stops adapting. If reselecting that rate
fails, reading stops. A speed confirmation never changes how the reader compares
reads.

On completion, failure and cancellation, the controller restores the configured
request with a live cancellation token. A current-speed query cannot reveal the
previous requested mode, so the controller never uses its result in place of
automatic mode. Cleanup sends no commands once the media has been removed or
replaced, so another disc never receives them. Numeric read-back can confirm the
request, show a different rate, or stay unchanged. An unchanged rate alone does
not prove that the drive ignored the command. Optional speed failures leave
ordinary reading usable and cannot establish fresh audio.

Lifecycle tests check that cleanup restores the configured request, including
Automatic, and never the initial measured rate. They inject a rejected cleanup
command after reading and check that successful audio is kept, the failure is
reported, the tray is released and automatic eject does not run.

## Spin-up

Warm-up reads through a known audio interval near the first requested source
position, with at most eight reads of up to sixteen sectors each, within the
adapter's limit. It wraps inside that interval on very short sources. It stops
after the next completed read at a two-second deadline, or after eight reads,
with cancellable waits between commands. The deadline and the waits use the
job's read clock, the same clock as read limits and cooling, so a test can run
them in simulated time. After a failed scratch read, normal
extraction still proceeds. Bad transfers and media changes are still treated as
errors. Completion means only that the warm-up finished. It does not prove a
steady spindle speed or cache eviction. An in-flight synchronous native call can
take its transport's timeout before the next cancellation check.

## Adaptive recovery

The secure reader sends one `ReadObservation` for each block after its ordinary
reads and one after each rereading round. Each observation holds the block's
source range, the commands issued and allowed, the rounds completed, the failed
commands, the number of the block's frames still open, and whether the block is
settled: every frame confirmed, or its rounds spent. The controller applies any
change before the reader's next command and tells the reader whether it sent a
speed command. The policy does not inspect PCM.

Each observation also says whether every read it reports was made at the
drive's current speed. The reader counts its commands and notes the count at
each speed change. It marks an observation of reads from before that point as
read at an earlier speed. In a sweep, the blocks after the one that caused a
change were read before the change.

Two kinds of block report differently. A block reread together with an earlier
block of its sweep reports the state those rounds left, and has no observation of
its own ordinary reads. When those rounds settled it, that settled observation is
its only one. A block read sector by sector reports each damaged sector like a
block of its own, and finally the whole block, settled, with the frames
delivered as suspicious.

The reader reports a sweep whose ordinary reads keep failing before it delivers
any of its blocks. When two of the sweep's commands have failed, the reader
reports the whole sweep as not settled before it issues the next command. That
report holds the frames of the blocks whose commands failed. Reads lost because
the cache could not be cleared do not count toward the two. The count starts
again with each sweep and after each such report, so every further report rests
on two failures at the speed then current. A single failure is often a stray
one, so it triggers no report. When the failures leave no command of the sweep to
issue, the reader reports nothing, and each block reports its own state when it
is delivered. After such a report, the reader reports the sweep once more when
its reads are made, as settled, with the blocks whose commands failed since.

An observation that is not settled means the block is about to be reread, or
the sweep is about to go on. The first one for a block or sweep reduces the
rate, and so does every later round, or report of the sweep, that did not help.
Reads made at an earlier speed never reduce it. The block still counts as
troubled, and the reader rereads it, or reads it by sector, at the current
speed, where failures reduce the rate again. Every reduction requests the
highest confirmed rate at most half the current one, or the lowest confirmed
rate when none is that low. A smaller step rarely changes how a damaged passage
reads, and Low quality has a single round to read it in. At the lowest confirmed
rate the policy requests nothing further.

Whether a round helped depends on what the reduction before it had to compare
with. The observation after the ordinary reads reports every frame open, so it
gives a reduction made on it no frame count to compare with. The first round
after such a reduction helps only when it confirms the whole block. Any other
round helps when it leaves fewer open frames than the fewest seen since the
reduction, counting from the observation that triggered a reduction made after a
round. When the reader reads the block sector by sector, it reads those sectors
at the rate reduced for the block. The first damaged sector then shows that the
reduction did not help, and a final observation without open frames shows that
it did. The policy judges a reduction made during a sweep by the sweep's
remaining commands. The reduction helped when none of them failed. Observations
of reads made at an earlier speed take no part in a judgement.

The lowest confirmed rate is a property of the drive. A drive whose slowest
audio rate is 10× answers every lower request with 10×, and no setting reads
slower.

The policy requests only rates confirmed during preparation. No new nominal
probes run while reading. A request that the drive does not confirm stops
adaptation for the session.

After 100 sectors of contiguous blocks that were read at the current speed and
delivered from their ordinary reads, the policy can raise the rate one confirmed
level within the current ceiling. That level can be a return to the selected
Automatic mode. These blocks reset the count:

- a block that needed rereading, including one settled by rounds made ahead of
  it;
- a block that reported a failed command;
- a block read at an earlier speed;
- a block that does not start where the previous one ended.

A later pass over the same audio starts the count again. A sweep's clean blocks
therefore do not count toward an increase after a change made during the sweep,
and the rate never rises twice without a command between the two changes. The
first confirmed reduction in a troubled block adds 70 sectors to the interval
required after the next acceleration or the next troubled block.
Further reductions in that block leave the interval unchanged, including those
for its sectors when it is read one by one. Unconfirmed commands do not
lengthen it. A sweep reported for its failed commands counts as one troubled
block. Nine cumulative troubled blocks read at the ceiling lower it one known
level and reset the interval to 100 sectors. The observation that lowers the
ceiling also halves the rate, so the rate never stays above it. These counters
last for one extraction session, and OAC does not save them as drive
capabilities.

The decrease after two failed reads, the decrease after a round, the stepwise
acceleration and the ceiling match how EAC changes speed in secure mode. OAC
deliberately requires clean audio before accelerating, halves the rate where EAC
steps down one level, keeps the rate after a round that helped, and can go
lower than EAC, which stays within two levels of its starting speed. See
[EAC's speed changes while rereading](SPEED_REFERENCE.md#recovery-slowdown).

Each confirmed reduction records the observation that triggered it and the last
observation at the reduced rate. "Progress observed" means a round at that rate
helped as defined above. It does not establish that the speed change caused the
progress. "Insufficient observations" means reading stopped before the block or
sweep reported anything read at the reduced rate. A reduction records its
trigger: `rereading_stalled` for a block, `sweep_commands_failed` for a sweep.
The rounds allowed by the recovery quality, the vote, cache precautions and the
reporting of suspicious positions do not depend on the speed.

## Native commands and reporting

Linux uses MMC MODE SENSE(10) page 2A and SET CD SPEED through SG_IO. If Linux
denies the latter on the read handle, the backend uses CDROM_SELECT_SPEED and
checks the reported rate through the same detection and extraction paths.
Windows uses the same read-only capabilities query through its existing optional
SCSI handle, and IOCTL_CDROM_SET_SPEED on the ordinary read handle. Query
permissions can differ from setter permissions. macOS uses DKIOCCDGETSPEED and
DKIOCCDSETSPEED. That query reports current speed only. The current and maximum
rates do not list every supported rate. When a query is unsupported, OAC does not
guess rates. Automatic mode maps to the documented `0xffff` optimal-speed command
on all three platforms. OAC does not use GET PERFORMANCE write-speed descriptors
as a read-speed list.

The human-readable EAC-style log keeps **Extraction speed**, calculated from
measured extraction work. Requested and reported rates, changes, restoration,
warm-up results and reduction evaluations are in `manifest.json` under
`result.drive_control`. They do not replace measured throughput and make no
audio-quality claim. See the
[EAC behavior and upstream APIs](SPEED_REFERENCE.md).

## Offline validation and limits

The virtual drive offers 1×, 2×, 4×, 6×, 8×, 12×, 16×, 24×, 32×, 40× and 48×
and answers any other request with its next rate at or above it. **Detect Read
Features** finds that list, and **Speed selection** then offers it.
The virtual scenario menu includes **Read errors that improve at lower speed**,
**Recurring read errors at higher speeds**, **Drive rounds speed requests**,
**Drive ignores speed requests** and **Drive speed control unavailable**. Use
Secure mode with reduction enabled and Medium recovery quality or higher for
the first scenario. Its fault needs 8× or less, which takes three halvings from
48×, one before each round. With reduction disabled, or at Low quality, every
read of the affected block fails and its audio is reported as suspicious.
Selecting 4× avoids its speed-dependent fault. Recurring errors exercise
separate damaged passages and clean intervals. The rounded scenario rounds
requests down, to 1×, 2×, 4×, 8×, 16×, 24×, 32× and 48×. The policy uses those
observed rates for later changes. Other scenarios also implement the ordinary
speed interface, and setting a rate never clears their simulated cache. The UI,
PCM readers and frozen AccurateRip and CTDB responses use the same paths as
other virtual-disc features.

Tests exercise native ABI buffers through hardware sessions, optional command
errors, restoration, cancellation, media replacement, discarded warm-up reads,
conservative freshness, exact PCM and offline verification from saved UI
settings. A macOS USB-drive check confirmed automatic restoration and selection
of three reported rates. On Linux the same drive answered the request for every
multiple in 28 commands and 0.6 seconds. It has 10×, 16×, 20× and 24×, and
returns 10× for every lower request. The earlier nine requests had not found its
20×. Broader physical coverage, Windows and Linux runtime behavior and the effect
of slowdown on other damaged discs still need hardware testing.
