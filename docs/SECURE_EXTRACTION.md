# Secure extraction

Secure mode reads every block of audio more than once and compares the reads.
It sits beneath sample correction, gap selection, checksums and output writing,
and runs against the virtual drive and the hardware read paths alike.
[Per-drive detection](DRIVE_DETECTION.md) supplies its cache and C2 settings.

The reader always delivers audio. Damage it cannot settle is written with the
best available values and reported as suspicious positions; it never fails a
job or withholds a file.

## Responsibilities

| Module | Responsibility |
| --- | --- |
| `core/models/recovery.py` | Settings, progress, observations and the read report |
| `core/extraction/secure/reader.py` | Sweeps of ordinary reads, positions for aligned sweeps, continuity check, delivery and the read report |
| `core/extraction/secure/rereads.py` | Rereading rounds of damaged blocks: references, votes, displaced reads, suspicious ranges |
| `core/extraction/secure/sectors.py` | Read a block the drive cannot read whole one sector at a time |
| `core/extraction/secure/commands.py` | Issue one read command; count what each reading operation issued and how it failed |
| `core/extraction/secure/blocks.py` | A swept block, its rereading state, the reader's findings and helpers shared by the above |
| `core/extraction/secure/reporting.py` | Progress, and the observations by which the drive's speed is lowered |
| `core/extraction/secure/vote.py` | Choose a block's audio from the reads of one round |
| `core/extraction/secure/alignment.py` | Find known audio in a shifted read; read one aligned command, for Secure and Fast alike; take a position from trial reads |
| `core/extraction/secure/displacement.py` | Measure how far a read's audio lies from its address |
| `core/analysis/disc_turns.py` | Recognise displacements of whole turns of the disc |
| `core/extraction/speed_policy.py` | Lower and restore the drive speed from block observations |
| `core/jobs/reading.py` | Create one reader per track pass and wire its callbacks |
| `core/extraction/block_digests.py` | Digest each pass's audio in fixed 20-sector blocks of the disc and find where Test and Copy differ |
| `core/devices.py` | Addressed PCM, freshness and normalized C2 flags |

Device adapters supply read data and status. They do not choose the policy.

## Reading a block

A track is read in blocks of 20 sectors, or fewer when the configured read size
or the drive's command limit less two sectors is smaller. Each command also
repeats the last two sectors of the block delivered before it. On a
[drive without accurate stream](#drives-without-accurate-stream) every command
reads guard sectors as well and is aligned before it is compared.

1. **Ordinary pass.** The block is read by two commands, or one when C2 error
   information is enabled. [Sweeps](#sweeps) decide when those commands are
   issued. The block is delivered when every command succeeded and returned
   fresh audio, the reads are identical, no frame carries a C2 flag, and the
   repeated sectors equal the audio already delivered.
2. **Rereading.** Any other outcome starts rounds of 16 commands. After each
   round the reads vote on the frames that are still open. Frames confirmed by
   a round keep their value; later rounds only work on the rest.
3. **Delivery.** Rereading stops when no frame is open or the rounds allowed by
   the recovery quality are spent. Open frames keep the value of the last vote
   and are reported as suspicious.

| Recovery quality | Rounds | Most commands per block |
| --- | --- | --- |
| Low | 1 | 2 + 16 |
| Medium | 3 | 2 + 48 |
| High | 5 | 2 + 80 |
| Extended | 8 | 2 + 128 |

A failed command and a response the drive served from its cache are not reads.
They are counted and take no part in a comparison or vote. Removed or changed
media stops the pass with an error.

A block whose reads keep failing is read again one sector at a time; see
[Unreadable blocks](#unreadable-blocks). What no command could read is
delivered as silence and is suspicious. A block that was being reread when the
pass was cancelled is recorded with what was still open, although its audio is
never delivered.

## Sweeps

A drive that caches audio answers an immediate repeat of a command from its
cache, so the two ordinary reads of a block must not follow one another. The
reader makes them in sweeps: it reads a stretch of blocks once from first to
last, reads the same stretch again, and then goes through the blocks in order
with both reads in hand. The stretch is long enough that reading it pushes its
own beginning out of the cache. No command is spent on clearing the cache
while the audio is healthy.

- **Length.** `DriveInfo.fresh_sweep_sectors` gives the shortest stretch whose
  second reading is new. The hardware layer derives it from the drive's
  measured cache rule; see [cache reading](CACHE_READING.md#when-a-read-needs-clearing).
  The reader rounds it up to whole blocks. A drive whose repeated reads are
  always new reports zero and is read block by block, as before.
- **Extent.** A sweep reads ahead only through audio the caller announced with
  `planned`, which an extraction job sets to the range its track pass will
  read. Without it a sweep ends with the current `read` call. When less than
  two sweeps of audio remain, one sweep takes all of it, because a shorter
  remainder would need the cache cleared for its second reading.
- **Commands that fail.** After the second command of a sweep that the drive
  fails, not counting a cache clearing that failed, the sweep is reported
  before it goes on, so that the rest of it can be read at a lower speed.
- **A block that fails.** It is reread; see [Rereading together](#rereading-together).
  The reads the sweep made of the undamaged blocks after it stay valid and
  are used when their turn comes.
- **After unconfirmed audio.** A swept command repeats the last two sectors of
  the block before it. When that block ended without confirmed audio, the
  repeated sectors are dropped and the next block is delivered without the
  continuity comparison, as it is when reading block by block.
- **A caller that reads elsewhere.** Reads the sweep made for blocks the
  caller did not ask for next are discarded.
- **With C2.** One read of each block is one sweep. A first read cannot come
  from the cache of an earlier one, so it needs no clearing either.

The reader asks for cache handling on every command and counts a response
that is not fresh as no read. Whether a command needs the cache cleared first
is decided by the drive session from the commands it has issued.

## Rereading together

Damage rarely affects one block. When a block has to be reread, the blocks
ahead of it in the sweep whose ordinary reads also failed are reread with it.
One pass reads every block that is still open once, and sixteen passes make a
round. Each block gets the same sixteen reads per round and the same vote as
it would alone. What changes is the cost: repeating one command needs the
drive's cache cleared before every repeat, while a pass needs it cleared once,
because that one clearing read lies between every block and its earlier read.

- A block that a round settles takes no part in later rounds.
- A block whose reads fail three times in a row leaves the round. A drive can
  spend seconds on a read before it reports failure, and sixteen of those per
  round is time without a result. A read that succeeds resets the count, and
  each later round tries the block again, at a lower speed when speed
  reduction is on.
- The audio before a block is only final when the block is delivered. For the
  block at hand, a vote that does not continue that audio settles nothing, as
  before. For a block reread ahead, the comparison is made on delivery: if its
  chosen audio does not continue what precedes it, nothing it settled counts,
  the rounds that are left are spent on it, and failing that it is reported as
  suspicious together with the block before it.
- Displaced reads of a block reread ahead are looked for in the audio the
  sweep holds before it.

## Unreadable blocks

A command fails as a whole when one of its sectors cannot be read, so one such
sector would cost its block's twenty. A block is read one sector at a time in
two cases: when every one of its ordinary reads failed, since the same command
would fail again and rereading it only spends the drive's timeout; and when
its last rereading round ended with three failed reads in a row.

- Each sector is read like a block of its own: the ordinary reads, then rounds
  of rereads with the same early stop. Damaged sectors of the block are reread
  in turn, as damaged blocks of a sweep are.
- A sector's command repeats no sectors before it. A command that also covered
  a damaged neighbour would fail again. The sectors of a split block are
  therefore not compared with the audio before them, and displaced reads are
  not measured among them.
- Only the sectors that could not be read are delivered as silence and
  reported as suspicious. `reread_ranges` still names the whole block.
- A drive without accurate stream is never read this way. A sector on its
  own has no audio before it to be aligned to, so a block whose reads keep
  failing is delivered whole as suspicious, as Exact Audio Copy does.
- Three sectors in a row that cannot be read end the attempt. The damage is
  then no single sector, and reading on would spend the drive's timeout on
  every sector that is left: on a physical drive, one such block took six
  minutes before this limit existed. Everything from the first of the three to
  the end of the block is delivered as silence and reported as suspicious,
  including audio after them that might have been readable.
- A drive that rejects commands of the size it advertises fails every block's
  commands and is read this way throughout: correctly, and slowly.
- The drive speed is lowered before each round of a sector, as for a block,
  so a sector gets rounds at lower speeds than its block did.

On a physical drive with a 512-sector cache rule, eight minutes on a damaged
track covered 31 blocks with a clearing read before every reread, 86% of the
time going to those reads. Reread together, the same eight minutes covered 237
blocks with 6% spent on clearing. What then dominates is the drive's own
timeout on reads it cannot make, about six seconds each.

## The vote

`select_audio` receives the reads of one round and their C2 flags.

- **Voters.** When more than half of the reads differ from one reference read
  in fewer than one byte in 44, only that group votes; the others returned
  audio from another position. Without such a group every read votes. On each
  frame, reads the drive flagged with C2 are left out while at least six
  unflagged voters remain.
- **Confirmed frame.** A stereo frame is confirmed when one value is returned
  by at least `voters // 2 + 2` of the voters, 10 of 16, and at least six reads
  vote.
- **Flagged support.** When flagged reads vote because fewer than six
  unflagged ones remain, a value that flagged reads return is confirmed only if
  the unflagged voters alone would confirm it: at least six of them, with the
  same majority among them. Otherwise the frame keeps the value but is not
  confirmed. It stays open for the next round, and it is reported as a
  suspicious position only if no round confirms it. A drive that cannot correct
  a frame conceals it, typically as the mean of its neighbours, and can return
  the same concealment on most reads; its C2 flags are then the only sign, so
  this rule is deliberately strict. Without C2 nothing distinguishes a repeated
  concealment from the audio, and the vote confirms it.
- **Other frames.** Each byte takes the value with that same majority. A byte
  without one is assembled bit by bit; a set bit wins an even split. Such a
  frame is written and reported as suspicious, even when every byte had a
  majority.

## Where Test and Copy differ

Test & Copy compares the two passes by their CRCs. To show where they
differ, each pass also keeps a 16-byte BLAKE2b digest of the audio it delivered
to its output in every block of 20 sectors, the reader's block size, counted
from sector zero of the disc (`core/extraction/block_digests.py`). The reader's
own blocks begin wherever a read begins and are shorter on a drive with short
commands, and a file's frames move with the offset correction and the gap
policy, so the blocks are fixed on the disc and addressed by source frames.
Copy's blocks are compared with Test's when a track's Copy completes. Blocks
whose digests differ are recorded in `TrackResult.test_copy_differences`,
adjacent ones merged, and reported in the log's OpenAudioCopy section, the
manifest and the extraction summary. A difference is not a suspicious position
and does not set the log's error flag, as in EAC; the whole-track mismatch
still keeps the disc in the drive when it is set to eject after reading.

## Continuity

Reads that agree with each other can still be wrong: a drive that loses its
position returns the same displaced audio on every command. The two repeated
sectors expose this. A vote whose repeated sectors differ from the audio
delivered before settles nothing. A block still out of step when its rounds are
spent is reported as suspicious in full, together with the block before it:
nothing shows which of the two the drive read from the wrong position.

After suspicious audio, the next block is not compared with it.

## Drives without accurate stream

A drive without accurate stream begins each command some stereo frames before
or after the position it was asked for. Two reads of the same sectors then
differ although both are right. With `SecureSettings.align_reads`, which
[drive detection](DRIVE_DETECTION.md) sets for such a drive, every command is
aligned before its audio is compared. `alignment.py` holds the search and the
reader the commands.

- **Guard sectors.** A command reads two sectors before the audio it is to
  deliver and two after it, as far as the readable audio goes. A block of 20
  sectors with its two repeated sectors is a command of 26. Blocks are smaller
  where the drive's command limit leaves less room: seven sectors are kept
  free for repeated and guard sectors, and a drive that accepts fewer than
  eight per command cannot be read this way.
- **Known audio.** The two repeated sectors are looked for in what the command
  returned: where they should lie, then one and two whole sectors either way,
  then frame by frame up to 570 frames each way, later in the read before as
  far earlier. A match is exact, all 1,176 frames. The command's audio is cut
  out where it was found.
- **No exact match.** The place within 127 frames at which the fewest bytes
  differ is taken instead. When the known audio is dependable, the command is
  issued up to three times before that. Such a read never passes as clean: the
  ordinary pass still requires the repeated sectors to equal the delivered
  audio byte for byte.
- **Each pass on its own.** In a sweep, a block's command is aligned to the
  end of the same pass's read of the block before; the first block of a sweep
  to the audio delivered last. The two readings are compared only after each
  has been aligned.
- **Rereads.** Each of the sixteen rereads of a round is aligned to the audio
  delivered before the block, once and without repeating. A block reread
  ahead is aligned to what the block before it holds so far, and is compared
  with the delivered audio when its turn comes, as before.
- **After suspicious audio.** The last two delivered sectors are kept for
  alignment whatever their state. The next block's commands are aligned to
  them by nearest match and without repeats, since wrong frames in them
  cannot match. Continuity is still only confirmed against confirmed audio.
- **At the edges.** Where no guard sector can be read, a command that began
  late gets its first frames from the known audio. A command that lacks audio
  it should deliver is no read.

### Taking a position

Where no usable audio precedes a block, nothing shows where its audio lies:
at the start of a pass, after audio that could not be read, and after
silence. Silence, or any one value repeated, matches at every shift alike.

The block's command is then read once with three sectors after its audio, and
sixteen more times as trial reads. Each trial is compared with the first read
by the two sectors that begin one sector after the sector in which the audio
first changes, or by one sector where the read ends too soon for two, up to
580 frames either way. The mean of the sixteen distances,
rounded, is taken as the position; a trial that is not found counts as zero.
The block's ordinary reads and rereads are aligned to the audio at that
position.

A block whose first read changes nowhere up to one sector past its audio needs
no position. It is compared as it was read, and that first read is the first
of its ordinary reads. Leading silence is therefore still confirmed by two
reads; it is not delivered from one read as Exact Audio Copy does.

The position is a mean, not a measurement of the disc. On a drive whose
commands begin late on average, all audio is delivered that much later, like
a read offset. After silence inside a track the position is taken again, so
the silence can come out a few frames longer or shorter than it is. Every
position is recorded in the read report.

### From one pass to the next

A reader lives for one track pass. The extraction job keeps what the readers
of the last two passes delivered last, three sectors each. A pass that begins
where one of them ended, or one sector before, is aligned to that audio and
takes no position. Its first block is also compared with that audio when it
was confirmed and the pass begins exactly at its end. Two passes are kept so
that in Test & Copy the copy of a track goes on from the track before it, as
its test did.

The extraction job keeps every position taken in its drive session, with the
audio at it. A later pass that needs a position for the same sectors aligns
its commands to that audio and reads no trials. Test and Copy of a track that
begins after silence therefore deliver the same samples; two means of sixteen
trials could lie a few frames apart and fail the comparison of the two
passes. The read report says whether a position was taken from the pass's own
trial reads or used again.

This is Exact Audio Copy's "Synchronize between tracks" by another mechanism.
Exact Audio Copy reads two sectors beyond the end of a track and keeps them
for an extraction that begins there. Here the next pass repeats the last two
sectors of the previous one, as every block does within a pass. A track that
begins after silence takes a position in Exact Audio Copy on every
extraction; here only its first pass in a drive session does.

### Checksum context and Burst mode

AccurateRip's search for other pressings needs up to 2,939 frames before and
after a track, which are read with plain commands beside the track's own
reads. With aligned reads each side is read in one command that also holds
delivered audio beside it. Two sectors of that audio are looked for in the
command as known audio is in the reader, and the context is cut out where
they lie exactly. They are taken next to the context, or, where the delivered
audio is silent there, from where it first changes after the context before
the track, or up to where it last changes before the context after it, as
far as one command reaches.

Context that cannot be placed so is not used: a failed command, audio that
was not found, or silence longer than one command reaches between the
delivered audio and the context. The pressing offsets that need it are then
reported as not checked, which is a partial search, not a mismatch. Context
read from a shifted command without placing it would give wrong pressing
checksums.

Burst mode reads with plain commands and aligns nothing, as Exact Audio
Copy's Burst mode does. Its checksum context is not aligned either.

## Read modes

Drive Options → Extraction Method offers EAC's four modes under its headings.

- **Secure** (Secure modes): the reader above, with the drive's features.
- **Paranoid** (Secure modes), EAC's oldest secure mode: the same reader, but
  every read is lined up as on a drive without accurate stream, C2 is not
  used, and each block is read twice in a row instead of in long sweeps. Its
  own **Disable CD-ROM drive cache** decides whether the cache is cleared
  before the second reading; on a drive that caches audio it must be ticked,
  or both readings could come from the cache. Clearing is made only before
  the second reading: the first adds audio the drive has not yet returned.
  One clearing per block makes this mode slow on such a drive; on one USB
  drive it read at about a third of real time. Like Secure mode it needs
  Detect Read Features first. The log writes `Track quality`.
- **Fast** (Synchronized modes), EAC's jitter-corrected mode
  (`core/extraction/synchronized.py`): each command reads a 20-sector block
  with the two sectors before it and guard sectors, and is lined up with the
  audio delivered before it by the same search as above. A command that does
  not hold that audio exactly is issued again, three times in all; then its
  audio is placed at the nearest match and the block is reported as a
  `Timing problem`, which counts as an error as in EAC. A track's first block
  has nothing before it and is taken where the drive delivered it, so on a
  drive without accurate stream a Fast rip is continuous but may lie a few
  frames from its address as a whole. Nothing is read twice for comparison.
- **Burst** (Burst modes): plain reads, nothing lined up or compared.

As in EAC, ticking "Make use of C2 pointers" ticks Accurate Stream and keeps
it ticked: C2 is read only with Accurate Stream.

## Displaced reads

A drive that loses its place returns intact audio from another position. After
each round the reader looks for every read's audio in what it has delivered:
the last 48 sectors and, when the vote continues them, the block being reread.
A read is displaced when at least two of its sectors occur exactly once in that
audio, at the same distance from where they were requested. A sector that
matches its own position by the vote's one-in-44 rule is in place, and silence
or a steady tone identifies no position. The measurement selects no audio and
changes no vote.

`RecoveryReport.displaced_reads` holds the distances for each reread block, in
stereo frames, negative for earlier audio. They are measured against the audio
that was delivered. When most reads of a block skipped the same way, the
delivered audio is the displaced audio and the correct reads are the ones
recorded, with the opposite sign.

### Skipped turns

Audio lies along one spiral read at constant linear velocity, so one turn holds
about 5,300 frames at the start of a disc and about 13,000 at the end of an
80-minute one. `disc_turns.py` bounds the turn at a sector from the limits of
IEC 60908, widened for longer discs: 1.1 to 1.4 m/s, a pitch of 1.4 to 1.7 µm
and a program area that begins at 24.5 to 25 mm. A displacement of one, two or
three times a length in that range is a whole number of turns: the pickup
crossed to a neighbouring turn of the spiral. A drive that only positions its
audio stream inaccurately strays by a fraction of a turn.

The reads are counted over a damaged stretch: a run of neighbouring blocks
that all had to be reread. A stretch is reported when at least three of its
rereads were displaced by whole turns and imply the same turn length within
2%. The job then adds one notice per track, shown in the extraction window and
written to the log as a `Warning:` line and to the manifest:

```text
Track 19: 78 reads between 0:00:16 and 0:01:08 returned audio from one turn of
the disc away. The drive keeps jumping across the disc's spiral there, which
points to a scratch or dirt on the disc at that spot. Cleaning the disc or
another drive may read it better.
```

The stretch is what ties the evidence to a place on the disc. A defect makes
the pickup jump wherever it lies, and on a physical drive that showed as one
or two displaced reads in each of sixty neighbouring blocks, never three in
one. A drive that settles in the wrong place after a seek also returns audio
from a turn or two away, but as single reads on audio that otherwise reads
fine, which never form a stretch.

The reads and the distance are measurements. The cause is an inference: a
defect on the disc is the usual reason a pickup jumps at one spot on every
pass, but a drive with weak tracking jumps where a better one does not. The
notice does not change a track's result; skipped reads that were outvoted leave
it `Copy OK`.

The bounds were checked against one physical disc. On a scratched 80-minute
pressing, reads near sector 331,177 were displaced by 12,924 to 13,050 frames
and once by 25,908; the range there is 11,466 to 14,371 frames a turn. A later
run with the present reader measured 12,876 to 12,888 frames across sectors
326,655 to 331,215 of the same track.

## Results

`RecoveryReport` describes one track pass in source disc frames, before sample
correction:

- `status`: consistent reads, no C2 errors detected, recovered by rereading, or
  suspicious positions.
- `read_commands`, `read_errors`, `nonfresh_reads`, `c2_marked_frames`.
- `reread_ranges`: blocks that needed rereading, whatever the outcome.
- `suspicious_ranges`: frames delivered without a confirmed value or out of
  step with the audio before them.
- `displaced_reads`: for each reread block, how far its displaced rereads lay
  from their address.
- `alignment`: only when the commands were aligned. The number of commands
  whose audio began away from their address with the smallest and largest
  distance in frames, negative for earlier audio; commands whose known audio
  was found nowhere; commands that lacked audio at an edge; every position
  taken, with its sector, the trial distances and their mean, and whether it
  came from this pass's trial reads, from the audio an earlier pass delivered,
  or from the position an earlier pass took; and the suspicious ranges that
  were reported for staying out of step.

The extraction log lists each suspicious range as `Suspicious position` and
ends such a track with `Copy finished` instead of `Copy OK`; see
[extraction logs](EXTRACTION_LOGS.md). The manifest keeps the exact frames. The
CTDB repair workflow receives the ranges as hints; see
[CTDB repair](CTDB_REPAIR.md).

Agreement between reads is not accuracy. A value the drive returns wrongly on
most reads is delivered as confirmed. AccurateRip and CTDB compare the result
with other copies of the disc.

Gap analysis and offset calibration use the same reader. They treat a result
with suspicious ranges as inconclusive.

## Callbacks

- `progress` receives a `RecoveryProgress` after every rereading command and at
  the end of a reread block. Ordinary reads report nothing.
- `observe` receives a `ReadObservation` after the ordinary pass and after each
  round. A block reread ahead reports what those rounds left in place of its
  ordinary pass, so it is never reported as about to be reread when it is
  not. A sector read on its own reports like a block, and a block read sector
  by sector then reports once more, settled, with the frames delivered as
  suspicious. When two commands of a sweep's ordinary reads fail and the
  sweep has commands left, the sweep is reported as a whole before it goes
  on, and once more when its reads are made. Each observation says whether
  its reads were all made since the last speed change; `observe` returns
  whether it changed the speed. [Drive speed control](DRIVE_SPEED.md) and the
  skip-on-error policy act on it before the next command.
- `effort` receives the planned and actual sectors requested for each block.

## Relation to Exact Audio Copy

At the drive, the reading follows Exact Audio Copy 1.8's secure mode: rounds
of 16 rereads, one, three or five rounds by **Error recovery quality**, and on
a drive without accurate stream, commands that repeat sectors before their
audio. How the reads of a round are judged is OpenAudioCopy's own, as
described above: reads more than one byte in 44 from the group are excluded,
then each stereo frame needs a majority, and bytes and bits are voted only for
frames that remain suspicious. A majority that needs reads flagged by C2 is
kept but suspicious, and the two repeated sectors are compared with the
preceding block.

Deliberate differences in what is read and reported:

| Exact Audio Copy | OpenAudioCopy |
| --- | --- |
| C2 selects a reading mode | C2 also removes flagged reads from a vote while enough others remain |
| A round is always sixteen rereads | A block leaves a round after three failed reads in a row |
| A block that cannot be read is lost whole | It is read sector by sector, and only the unreadable sectors are lost |
| A sweep is at most 500 sectors and what follows a mismatch in it is read again | A sweep is sized from the drive's measured cache rule, and blocks after a mismatch keep their reads |
| Before a reread the cache is cleared with 500 sectors from the block onward, and failed clearing reads are ignored | The clearing read lies before the block where possible, and a failed one is replaced by another window |
| Rereads are aligned on every drive | Only on a drive without accurate stream |
| No aligned mode uses C2 | The same: C2 is not used with aligned reads, and the reader refuses the combination |
| Near the end of the readable audio the four guard sectors are all read before the command's audio | Guard sectors are read only where they exist, and a command that lacks audio is no read |
| A command that does not hold the known audio is always issued three times | Only when the known audio is dependable: confirmed audio, the same pass's own reads, or a position from trials |
| A reading stops at the first command that cannot be aligned and the stretch is read again once | The block is reread in rounds like any other |
| A position is taken only at the start of an extraction, from 27-sector reads with 500 sectors read elsewhere between them | Wherever no usable audio precedes a block, from reads of the block's own command; the drive session clears the cache as for any repeated command |
| Leading silent sectors are delivered from one read | They are read twice and compared |
| The two sectors after a track are read for the next extraction | The next pass repeats the last two delivered sectors; the last two passes are kept |
| Each extraction takes its own position after silence | A later pass in the same drive session uses the position an earlier one took for the same sectors |
| The log does not say how far commands were shifted | It is recorded in the read report |

## Limits

- On a drive without accurate stream the sample position rests on the mean
  of sixteen reads wherever one is taken. Passes in one drive session share
  it, but two extractions each take their own. Their audio can then lie a few
  frames apart, and their checksums differ, although neither read is wrong.
  Only comparison with another copy of the disc shows which position is
  right.
- A command that begins more than 570 frames from its address is aligned only
  when it is a whole sector or two off. Anything else surfaces as suspicious
  positions.
- Audio that repeats with a period shorter than the drive's shifts is aligned
  to the nearest repetition, which can be the wrong one. Audio that resumes
  after silence within two sectors of a block's end is the case the third
  guard sector covers; a drive that strays more than a sector is not covered.
- Taking a position costs seventeen commands of a whole block, each of which
  needs the cache cleared on a drive that caches audio.
- On a drive without accurate stream, the later pressing offsets of a track
  that ends in silence longer than one command can read with its context are
  not checked, nor the earlier offsets of a track that begins with such
  silence. Burst mode is read without alignment.
- A block is the unit of rereading, and of reporting unless its commands fail
  outright. Damage that returns wrong audio, not a failed command, leaves the
  frames that no vote settled suspicious wherever they lie in the block.
- A sector that cannot be read still costs its failed reads: the block's
  ordinary reads, then the sector's own and three rereads per round, each as
  long as the drive takes to give up. A block that cannot be read at all costs
  its ordinary reads and three sectors.
- Reads that drop or repeat samples at varying positions can agree with each
  other after the last such position. Within a single block only AccurateRip
  and CTDB show this; across blocks the continuity check reports it.
- A sweep holds its reads in memory until their blocks are delivered: two
  readings of up to two sweep lengths. At the largest cache rule detection can
  save, 8,192 sectors, that is about 160 MB while the two readings differ.
- Progress advances a sweep at a time on a drive that caches audio.
- A track shorter than a sweep, and the first block of each track after the
  checksum context read before it, still cost one clearing read.
- A single damaged block is still reread with a clearing read before each of
  its rereads; there is nothing to read in turn with it.
- A drive that fails a read after a long internal timeout spends that time on
  every reread of an unreadable block.
- Displaced reads are only measured while a block is reread, and only against
  audio already delivered. Audio from beyond the block, the usual result of a
  jump forward, is not located, nor is a jump back of more than 48 sectors.
- With C2 enabled, a single ordinary read that skipped part way, carries no C2
  flag and still begins with the preceding block's audio is delivered as read.
  The next block then fails the continuity check.

## Validation

`tests/secure_reading/` checks the vote and the reader against scripted
virtual-drive faults with independently authored audio. The
[virtual disc](virtual-disc.md) scenarios exercise complete jobs. Neither is a
comparison with Exact Audio Copy on a physical drive; that comparison has not
been made.
