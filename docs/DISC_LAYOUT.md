# Disc layout discovery

**Action → Detect Gaps (F4)** starts immediately in the compact **Detect Gaps**
window: **Detecting Pre-Track Gaps**, the current track, and **Cancel**. It reads
pregaps for the whole disc, independent of track selection. The window closes
when finished and updates the grid automatically. Completed gap detection is
reused for the loaded disc. There is no Detect/Apply step, query counter or
results panel.

Start, Length, Size and the selected-track duration follow the selected gap
policy, including when it changes after detection. The UI derives these values
from the existing audio-range planner. TOC positions and metadata
durations stay unchanged. Until required boundaries are known, the grid keeps
the TOC display; extraction still rejects unresolved gap ownership.

The worker stages a result without replacing edited metadata, track selection,
gap-placement policy or checksum history. Cancellation, media replacement and
fatal transport failures discard that result. Partial successful observations
are applied with unresolved gaps still unknown and the affected tracks named
in the main-window notice. They cannot silently continue an operation whose
required boundaries remain unknown.

CUE/image commands also discover higher indices. The same compact window changes
to **Detecting Track Indices**, with the current track and index. F4 does not
perform this extra search. Gap-dependent track output without a CUE needs only
pregaps. A later data session's unknown pregap does not block a complete audio
session; a data pregap in the same session still bounds the preceding audio.
Cancellation or shutdown prevents any queued Save As/extraction continuation.

The virtual workspace exercises these paths through its ordinary hardware
session and generated subchannels. Simple fixture drives can instead declare
their geometry directly.

## Geometry and ownership

`DiscLayout.sessions` retains every complete session's track range and observed
A2 lead-out. Full-TOC decoding requires each session's A0/A1/A2 markers and all of
its track descriptors. Session boundaries are never inferred from audio/data
transitions or a fixed distance between tracks.

`DiscTrack.start` remains TOC INDEX 01. `end` is the readable track extent, which
can be shorter than the next INDEX 01 in a supplied virtual layout. Discovered
`TrackIndex` records contain sector addresses; `pregap_known` and
`indices_complete` record separate findings. An unknown pregap is displayed as
unknown, not zero. A partial result can therefore make a selected extraction
possible without claiming that the whole disc has been measured.

`core/layout/subchannel.py` decodes raw Q. `retrieval.py` keeps requested and
reported coordinates separate; `calibration.py` confirms their correction against
a known TOC INDEX01 transition. `observations.py` validates normalized positions
and `discovery.py` searches transitions. `detection.py` selects the retrieval
method. These modules have no Qt, native API or HTTP dependencies. Hardware
adapters transfer raw P-W or typed MMC current-position observations. `application/layout.py` owns the inspected session
and its final media check; the UI owns progress, cancellation and committing
results for the still-current disc. `requirements.py` identifies the boundaries
needed for audio output, independently of unrelated data-session geometry.

## Position reports

Each requested sector supplies 96 interleaved P-W symbols. Q is bit 6, MSB first.
The decoder checks the complemented CRC-16/CCITT, strict BCD and time ranges.
ADR 2/3 catalog and ISRC packets do not report sample positions; see
[Sectors without a position](#sectors-without-a-position) for how the search
places them.

For A, the requested-sector coordinate is calibrated and the embedded Q address
must equal the resulting physical sector. For B/C, the reported absolute position
is calibrated; it is never relabelled as the requested seek/play position.
Calibration supplies the reported-coordinate correction separately from the
physical request. An initial stale position therefore cannot redirect later
requests. If the desired coordinate is missing, the nearest observation from the
whole window guides a bounded retry within the original session/audio interval.
B retains a seek adjustment only after two independent acquisitions return their
exact targets with that adjustment. Cached observations cannot establish it, and
it is kept separate from the correction confirmed at the TOC transition.
Lead-out reports (`0xAA`) remain valid observations but do not contribute
calibration candidates. A window containing only lead-out cannot establish a
correction; unknown ordinary tracks and inconsistent program timing still fail
validation.
INDEX 00 counts down to INDEX 01; INDEX 01 and higher count from the TOC start. Track/type and
observed index order must agree. Conflicting valid packets abort discovery;
missing or corrupt packets leave affected boundaries inconclusive. A search
uses the standard monotonic track/index ordering, not a full-sector
scan of arbitrary nonconforming subcode.

After Method A calibration, every packet's absolute address must match its
requested sector minus the measured correction before it enters the observation
cache. A CRC-valid stale packet is discarded, so a later correctly addressed
packet cannot create a false conflict. Two valid observations for the same
calibrated position that disagree still abort discovery.

One damaged absolute-address bit can be recovered under stricter conditions.
The request position must already be calibrated using unchanged, CRC-valid Q.
The TOC start plus the packet's unchanged program-relative time must give that
same position. Replacing only the absolute MSF bytes must change exactly one
bit and pass the **received** CRC. Both adjacent positions must be unchanged,
CRC-valid packets with consistent timing and index order from the same window.
A second window must confirm the correction or return the identical position
uncorrupted, even with Inaccurate selected. Debug logging records the original
packet when a correction is accepted. INDEX 00 countdowns cannot supply a
correction; track, index, relative time, flags and checksum bytes are never
rewritten. Adjacent damaged packets cannot validate each other.

The strict Q decoder remains unchanged in behavior. This recovery belongs to
calibrated layout acquisition, not metadata/emphasis decoding or PCM reading.
It is bounded error correction, not a guarantee against arbitrary multi-bit
damage. EAC's gap detection instead accepts Q without checking its CRC and
corrects track and index values from neighbouring frames. OAC does not adopt that unchecked repair. CUERipper
rejects wrong nonzero CRCs and can fall back to current-position queries;
cdrdao's scan skips packets failing CRC/consistency. Neither skipping a boundary
packet nor accepting a narrowed search bracket establishes its exact position.

References: [CUERipper position search](https://github.com/gchudov/cuetools.net/blob/master/CUETools.Ripper.SCSI/SCSIDrive.cs),
[cdrdao scan](https://github.com/cdrdao/cdrdao/blob/master/dao/CdrDriver.cc).
The virtual condition **Damaged and stale gap positions** exercises both faults
through ordinary hardware-session discovery with generated, private-data-free Q.
It also holds a frame on a gap boundary that fails its checksum until the drive
has read elsewhere; see [Reading a boundary sector again](#reading-a-boundary-sector-again).

The default budget is 12,000 acquisition calls and 180 seconds, with three
attempts per sector. A window may be split to respect the adapter transfer limit;
B acquisition uses up to 64 polls after one seek, at command cadence. C acquisition
uses up to 160 polls during playback. Both have a two-second collection
deadline, with a 15-second timeout on each synchronous native command. Cancellation is checked between requests. The budget cannot
interrupt a synchronous Darwin or Windows kernel call; its result is rejected
after cancellation or deadline expiry.
Playback-complete status does not end collection: it may still describe the
previous PLAY command. C collects until its poll/time budget expires and always
attempts STOP afterward, including on cancellation or failure.
The decoder keeps audio status separate from command success. B accepts valid
positions with a latched playback-error status (`0x14`); C treats that status as
a failed playback acquisition and still attempts STOP. Transport failures and
malformed position data remain errors for both methods. This allows automatic B
fallback after C's playback fails without weakening position validation.

## Sectors without a position

At least nine of any ten frames on a disc carry a position. The others hold the
catalog number or an ISRC, and a damaged frame is no more use. Rereading does
not help with the first kind: that is what the disc holds at the sector. The
search therefore never requires a position frame at one particular sector.

- **Between two frames.** Track and index numbers never decrease along a
  session. A sector between two position frames of the same track and index
  has that track and index. This is the rule the search has always relied on
  to divide its bracket; it now also settles the sectors beside a transition.
- **INDEX 01.** Its place comes from the TOC. Relative time counts from INDEX
  01 and every frame is validated against it, so any INDEX 01 frame of the
  track within four sectors of the start confirms the TOC.
- **The end of a track.** The last position frame within four sectors of the
  end names the highest index. An index that began in the final sectors after
  that frame would not be seen.
- **The first pregap of a session.** Nothing precedes it, so every sector
  before the first track belongs to it, readable or not. This also covers a
  drive that returns Q with a constant displacement, where the first or last
  sector can only be reached by a request outside the disc.
- **Across a transition.** When exactly one sector without a position lies
  between the last frame before a transition and the first frame after it,
  the index begins at that sector or the next. A pregap is taken to start at
  the next sector: the doubtful sector is counted to the track that ends.
  INDEX 02 and higher are taken to start at the doubtful sector. Both results
  are marked: `TrackIndex` has `approximate` set, and a CUE sheet carries `REM
  WARNING "Track NN INDEX II is known to within one sector"`.
- **The sector just before INDEX 01.** By the same rule, when this is the
  doubtful sector nothing is left before INDEX 01, and no pregap is recorded.
  A track that follows on without a gap is common and a one-sector pregap is
  not.
- **Two or more such sectors across a transition** leave it undetermined. The
  track before it still has its higher indices searched in the audio known to
  be its own.
- **After a data track**, the first part of an audio track's pregap is
  recorded as data, as the standard requires. A position frame of INDEX 00
  whose kind is that of the preceding track is accepted.

On 200 random twelve-track discs with catalog and ISRC frames at 2% of
sectors, no index reported as exact was misplaced and no track without a gap
was given one. Of 1,283 pregaps, 40 were approximate: 19 at the true sector
and 21 one sector after it. Of 1,756 higher indices, 70 were approximate: 31
at the true sector and 39 one sector before it. 3 of 2,400 tracks stayed
undetermined. Methods A, B and C at Accurate gave the same counts, B and C
with a drive that repeats the previous position on those sectors. The frames
were placed at random, which is harsher than the nine-in-ten rule. These are
simulated discs, not drives.

### Reading a boundary sector again

A catalog-number or ISRC frame is recognised by its checksum, its mode and the
frame count in its last byte, which continues the absolute time and must be
that of the sector asked for. A frame the drive returned from another place
seldom carries the same count. A sector recognised this way is not read again
during that measurement.

Any other sector that gave no position can read correctly another time: a
frame that failed its checksum, a frame for another sector, a failed read.
When such a sector is the one left on a transition, it is read again before
the search settles for "within one sector". The number of new reads is the
accuracy's attempts per coordinate: one at Inaccurate, three at Accurate, five
at Secure. A sector that then reports a position is placed exactly.

A drive answers a repeated request from its buffer, so asking again would
return the same damaged frame. Method A therefore reads 600 sectors elsewhere
before each of these reads, as in
[Retries after a misplaced window](#retries-after-a-misplaced-window). B and C
seek or play anew for every acquisition. The rereads are counted against the
work limit and stop on cancellation. A plain addressed session without a
retrieval method, as used for the first pregap's negative extension, can only
ask again.

### Methods B and C

READ SUB-CHANNEL returns a position the drive decoded itself and never says
why a sector's position is missing. A drive may repeat the previous position
while it is on a catalog or ISRC frame, or leave out a damaged frame. Either
way the address of that sector is never reported, and the search treats it as
a sector that gave no position: read again as above, then placed on the same
side as with method A and marked approximate. Every acquisition is bounded by
the attempts per coordinate, the work limit and cancellation, so the search
ends whether or not the drive ever reports the sector.

Two things remain with the drive and the hardware adapter:

- A drive that fills in the address of such a sector and carries over the
  track and index of the frame before it reports a boundary that looks exact.
  It can be one sector late, on the same side as the rule above, and is not
  marked.
- A current-position response whose mode field says catalog number or ISRC
  (2 or 3) carries no address. Such a poll is left out and the search goes on
  with the others. Any other malformed response is still an invalid response,
  which ends detection with that method. A drive that answers this way has
  not been observed; B and C have no physical-drive coverage.

### What EAC does

The comparison is with the results of EAC 1.8.

- **Method A** accepts frames without checking the Q checksum or the frame's
  mode, and corrects a frame that disagrees with its neighbours. A frame
  between two tracks that carries a catalog number or ISRC instead of a
  position goes, for most numbers, to the track that ends, which is the rule
  above, including no pregap before a track that follows on. For a catalog
  number of zeros, or one whose third and fourth digits are 00, it goes to the
  track that begins; before a track without a gap EAC then reports a
  one-sector pregap. OAC does not make the result depend on the digits of the
  catalog number.
- **Between two indices of one track** such a frame goes to the index that
  begins, which is the rule above for INDEX 02 and higher.
- **Methods B and C** use READ SUB-CHANNEL answers without checking their mode
  or status. A sector that is never reported is counted to what ends. OAC does the same for a pregap. For INDEX 02
  and higher it keeps method A's side, one sector earlier than EAC's B and C,
  so that the three methods agree.
- **Ending.** At Accurate and Secure, EAC's B and C repeat their sweeps until
  the two addresses are adjacent, with no limit other than Cancel. At
  Inaccurate they stop after eight sweeps. OAC always stops.
- EAC reads no sector again because its frame was unusable, marks no result
  as approximate and always returns a number. Its Secure setting takes the
  largest of three measurements. OAC takes a sector two of them agree on and
  only falls back to the largest when all three differ.

## Retries after a misplaced window

A drive can settle in the wrong place after a seek and return the Q of sectors
a turn or two away, and it answers a repeated request from its buffer. A retry
of the same window would then repeat the same frames. Before retrying, method A
reads 600 sectors of subchannel well away from the window, so that the drive
seeks to it and reads it again. On a physical drive this was the difference
between one track's gap going undetermined about one run in four and all runs
resolving it.

## Undetermined gaps

Output is not withheld because a gap could not be determined. When detection
leaves an audio track open and an operation needs it, `without_undetermined_gaps`
treats the track as having no gap and no further indices, and sets
`DiscTrack.gap_assumed`. Nothing was measured, and the reports say so: the
status line names the tracks, the extraction result carries a warning for
each, and a CUE sheet omits their INDEX 00 and adds a `REM WARNING`. Audio
split at INDEX 01 is unaffected; with gaps appended to the next track or left
out, such a track's gap stays with the track before it.

The disc's first track is the exception. Every sector before it belongs to its
pregap, as [the first pregap of a session](#sectors-without-a-position) says, so
the TOC establishes that pregap without a measurement: `without_undetermined_gaps`
gives the track an INDEX 00 at sector 0 and does not mark the gap as assumed. An
image still starts at sector 0 and a CUE sheet still has the first PREGAP. Only
the higher indices, when they were also left open, are assumed to be none, and
the sheet and reports name them. A later session's first pregap has no such
lower bound and is treated like any other.

A data track is handled differently. Its pregap is where the audio before it
ends, and assuming none would read data as audio. When detection leaves open
the pregap of a data track that follows audio in the same session,
`without_undetermined_gaps` keeps that pregap unknown: no INDEX 00 is recorded
for the data track and none is written to a CUE sheet. It sets
`DiscTrack.data_boundary_assumed` on the data track instead. The audio track
before it then ends `DATA_CODED_PREGAP_SECTORS` (150) sectors before the data
track's INDEX 01, and never before its own INDEX 01. ECMA-130 clause 20
requires the last 150 sections of such a pregap to be recorded as data;
everything before them may be audio. The audio-coded part of the pregap, 75
sections or more of pause on a compliant disc, therefore stays with the audio
track under every gap policy, like any other undetermined gap. cdrdao ends the
audio at the same place; EAC reads up to the data track's INDEX 01.

`audio_end_before_data` is the one rule every consumer uses: readable regions,
Method C playback bounds, track, image and range planning, read-offset
correction, pre-emphasis regions and the hardware session's read check.
Samples a read-offset correction asks for past the assumed end follow the
missing-sample policy. A pregap measured later replaces the assumption. Until
the boundary is measured or assumed, the audio track's program stays excluded
and extraction asks for gap detection first. An audio track shorter than 150
sectors directly before the data track has no audio left under the assumption
and is not extracted.

Nothing was measured, and the reports keep that apart from the assumption. The
status line names the data track. The plan and the extraction result carry one
warning that the pregap could not be measured and a second that names the
assumed last sector and what a longer or shorter pregap would mean. The text
log records the sectors read and that the pregap was not measured in the
track's lines, and the assumption as a warning. The manifest has both warnings
and the flag, and a CUE sheet gets both as `REM WARNING` lines in the same
words.
AccurateRip and CTDB stay Unavailable for this layout, so no verification
window extends a read past the boundary. CD copying refuses a disc with a data
track and is unaffected.

If the disc's data-coded interval is longer than 150 sectors, the end of the
file holds read errors on a drive that checks the sector type, or noise on one
that does not. If the pregap is shorter or absent, up to two seconds of audio
are not read. Two measured refinements are not implemented: ending the track
at the first sector the drive refuses with ILLEGAL MODE FOR THIS TRACK
(05/64/00), and scanning the end of the track for the CD-ROM sync pattern.

## Native reads

| Platform | Request | Address unit | Returned data |
| --- | --- | --- | --- |
| macOS | `DKIOCCDREAD`, unknown sector type, full main channel + subchannel area 0xF9 | LBA × 2448 | 2352 main bytes + 96 raw P-W bytes/sector |
| Linux | MMC READ CD, any sector type, no main channel, raw P-W selector 1 | LBA | 96 raw P-W bytes/sector |
| Windows | `IOCTL_CDROM_RAW_READ`, `RawWithSubCode` = 5 | LBA × 2048 | 2352 main bytes + 96 raw P-W bytes/sector |

macOS and Windows remove each sector's main-channel bytes. Requesting the main
channel on macOS accommodates drives that reject subchannel-only reads. Its
address and transfer lengths use the same 2448-byte selected-area size.
All platforms enforce exact
transfer length and their existing adapter limits. The shared session checks
media before and after transfer, preserves exclusive ownership and permits data
subchannels without admitting data as PCM. Unsupported commands fail explicitly.
Subchannel queries never acquire audio freshness IDs or participate in voting.

## Retrieval selection and accuracy

Drive Options → Gap Detection offers Automatic and explicit A/B/C overrides.

| Method | Acquisition | Coordinates used by search |
| --- | --- | --- |
| A | Addressed raw P-W window of up to 25 sectors | Requested sector, minus calibrated correction |
| B | SEEK(10), then repeated READ SUB-CHANNEL current positions | Reported absolute LBA, minus correction |
| C | Bounded PLAY AUDIO(12) window, collect current positions, STOP PLAY/SCAN | Each reported absolute LBA, minus correction |

Automatic tries the last successful method, then the remaining A/B/C methods.
Every attempt recalibrates on the current disc. Unsupported commands, command
permissions and inconclusive position reports permit another method; cancellation, media
changes and contradictory valid observations abort. An explicit override never
silently switches method. Partial results from different methods are not merged.

The selected method, accuracy and last successful method are atomic CFG records
under `drive-gaps/`, keyed by device, model, firmware, transport and environment.
Profile choices supply defaults when no drive record exists. Calibration is
never persisted across discs. Virtual-drive records use the isolated workspace.
There is no qualification catalog or second enablement gate.

| Accuracy | Attempts per coordinate | Boundary confirmations | Complete boundary measurements | Work limit |
| --- | ---: | ---: | ---: | --- |
| Inaccurate | 1 | 1 | 1 | 1,200 acquisition calls / 60 s |
| Accurate | 3 | 2 | 1 | 12,000 calls / 180 s |
| Secure | 5 | 3 | 3 | 24,000 calls / 300 s |

Each repeated measurement clears cached observation windows. The attempts per
coordinate are also the number of new reads of a boundary sector that gave no
position; see [Reading a boundary sector again](#reading-a-boundary-sector-again).
At Secure each boundary is measured three times. A sector found by two of
them is taken. When all three differ, the latest is taken, as EAC takes the
largest of its three, and the three sectors are written to the application log
as a warning. The index is exact only if every measurement that found the
sector placed it exactly. Secure also repeats calibration, which must agree.
These are deliberate departures from EAC, whose Accurate setting can repeat
until cancelled and which always returns a number. Even Inaccurate requires a validated transition; it cannot
turn missing observations into zero gaps.

Calibration uses relative timing to propose a correction, then reads both sides
of a known INDEX01 transition to confirm it. Inconsistent initial windows are
retried as complete acquisitions within the selected accuracy's attempt limit;
a stale first response cannot permanently rule out an otherwise usable anchor.
No observation from a rejected window establishes calibration. Method B retains neighboring
observations from the same seek instead of restarting after each sample.
A prior playback-complete status does not terminate its position polls.

Linux B/C uses SG_IO. Windows B/C uses synchronous buffered SCSI_PASS_THROUGH on
a lazily opened shared read/write handle to the same CD-ROM class device; normal
audio keeps its read-only handle. C always attempts STOP in `finally`, including
cancellation during PLAY, and uses an independent cleanup token. The session lock
and media checks cover the whole command sequence. Qt speaker playback is not
involved.

The macOS BSD CD interface currently supplies A only; manual B/C reports
unsupported. Some Linux kernels reject PLAY AUDIO(12) without elevated command
access. The app reports that limitation; it neither changes permissions nor
substitutes a different command for a manual selection.

## Extraction and verification

`DiscLayout.audio_regions()` defines readable PCM for both hardware and virtual
sources. Regions can join adjacent audio tracks within a session, including
known audio pregaps. They cannot cross a session hole or data pregap. A same-session
audio track followed by data ends at that data track's measured INDEX 00, or at
the assumed data boundary once detection has left the pregap open.

Gap policy changes output ownership. The track checksum span ends at the next
INDEX 01 within the session, or the session's A2 for its final track. Sample offsets
remain bounded by available audio and use the existing explicit missing-sample
policy. An intersession hole is never included as track program audio.

AccurateRip identity remains separate: audio starts and the **final disc lead-out**
form id1/id2; all TOC tracks participate in CDDB identity. Verification supports
ordinary audio, leading-data then contiguous audio, and conventional CD-Extra.
Multiple audio sessions, interleaved data/audio and same-session trailing data
report Unavailable until their checksum-boundary conventions are established.
An observed CD-Extra A2 inconsistent with the conventional flattened-TOC boundary
also reports Unavailable. These layouts can still be extracted.

## Current limits and validation

LBA zero is the first discoverable address. Negative lead-in pregaps are not probed.
A later session's first pregap has no safe lower bound in the available full TOC and remains unknown; its program indices can still be discovered.
No pregap is guessed for an audio track, and no 11400/6900-sector session
correction is applied. One position is assumed: the end of the audio before a
same-session data track whose pregap detection left open. It lies 150 sectors
before that track's INDEX 01, is marked `data_boundary_assumed` and is reported
as an assumption (see Undetermined gaps). The data track's own pregap is still
recorded as unknown.
A/B/C command families and accuracy choices are implemented with native search
and validation. Their full physical-drive compatibility coverage is unverified.
Calibration requires consistent timing and a readable known INDEX01 transition;
without a readable predecessor only zero correction is accepted. A delayed raw-Q
response can leave endpoint samples unavailable; the search places those
sectors from their neighbours. A one-sector pregap whose only sector carries no
position frame is reported as no pregap. C requires known audio bounds
and cannot play through an unknown audio/data pregap; once the data boundary
is assumed, C may play up to it. Testing gaps for silence
is a separate implemented operation; see [gap-silence testing](GAP_SILENCE.md).

Deterministic tests cover raw-Q decoding, search faults, session TOCs, HTOA at
nonnegative and bounded negative LBAs, higher indices, mixed-mode boundaries, output/verification
ranges, cancellation and changed media. Native buffer fixtures test platform
commands and transfer sizes; SDK checks validate ABI declarations. Physical-drive
validation is deferred, and Windows runtime behavior has not been tested locally.

## References

- [cdrdao raw-Q decoder](https://github.com/cdrdao/cdrdao/blob/4b9e97fba355bb4e19ced1a9829caa318b9eb3bf/dao/PWSubChannel96.cc)
  and [Q encoder](https://github.com/cdrdao/cdrdao/blob/4b9e97fba355bb4e19ced1a9829caa318b9eb3bf/dao/PQChannelEncoder.cc)
  establish packing, CRC and relative timing.
- [CUETools AccurateRip identity](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.AccurateRip/AccurateRip.cs#L1289-L1315)
  corroborates full-disc identifiers.
- [Apple CD media API](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMedia.h)
  specifies offsets in the requested sector size.
- [Microsoft track modes](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddcdrm/ne-ntddcdrm-_track_mode_type)
  and [RAW_READ_INFO](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddcdrm/ns-ntddcdrm-__raw_read_info)
  specify mode and address units.

- [Microsoft SCSI pass-through API](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddscsi/ni-ntddscsi-ioctl_scsi_pass_through)
  specifies synchronous class-device access and read/write handle requirements.
- [Apple BSD CD interface](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMediaBSDClient.h)
  lists the current CD ioctl surface.

First-track negative-area discovery and the hidden-audio workflow are described
in [HTOA.md](HTOA.md).
