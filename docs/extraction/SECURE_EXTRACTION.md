# Secure extraction

Secure mode reads every block of audio more than once and compares the reads.
Sample correction, gap selection, checksums and output writing all work on the
audio it delivers. It runs against the virtual drive and the hardware read
paths alike. [Per-drive detection](../drives/DETECTION.md) supplies its cache
and C2 settings.

The reader always delivers audio. It delivers damage it cannot settle with the
best values it has and reports it as suspicious positions. The job still
completes and writes the file.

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

Device adapters supply read data and status. The core modules above choose the
policy.

## Reading a block

The reader reads a track in blocks of 20 sectors, or fewer when the configured
read size or the drive's command limit less two sectors is smaller. Each
command also repeats the last two sectors of the block delivered before it. On
a [drive without accurate stream](#drives-without-accurate-stream) every
command reads guard sectors as well, and the reader aligns it before comparing
it.

1. **Ordinary pass.** The reader reads the block with two commands, or one
   when C2 error information is enabled. [Sweeps](#sweeps) set when it issues
   those commands. It delivers the block when every command succeeded and
   returned fresh audio, the reads are identical, no frame carries a C2 flag,
   and the repeated sectors equal the audio already delivered.
2. **Rereading.** Any other outcome starts rounds of 16 commands. After each
   round the reads vote on the frames that are still open. Frames confirmed by
   a round keep their value. Later rounds work only on the rest.
3. **Delivery.** Rereading stops when no frame is open or the rounds allowed by
   the recovery quality are spent. Open frames keep the value of the last vote,
   and the reader reports them as suspicious.

| Recovery quality | Rounds | Most commands per block |
| --- | --- | --- |
| Low | 1 | 2 + 16 |
| Medium | 3 | 2 + 48 |
| High | 5 | 2 + 80 |
| Extended | 8 | 2 + 128 |

The reader counts a failed command and a response the drive served from its
cache, and leaves both out of every comparison and vote. Removed or changed
media stops the pass with an error.

When a block's reads keep failing, the reader reads it again one sector at a
time; see [Unreadable blocks](#unreadable-blocks). It delivers what no command
could read as silence and reports it as suspicious. When the pass is cancelled
while a block is being reread, the reader records that block with the frames
still open and never delivers its audio.

## Sweeps

A drive that caches audio answers an immediate repeat of a command from its
cache, so the two ordinary reads of a block must not follow one another. The
reader makes them in sweeps. It reads a stretch of blocks once from first to
last, reads the same stretch again, and then goes through the blocks in order
with both reads in hand. The stretch is long enough that reading it pushes its
own beginning out of the cache. While the audio is healthy, the reader spends
no command on clearing the cache.

- **Length.** `DriveInfo.fresh_sweep_sectors` gives the shortest stretch whose
  second reading is new. The hardware layer derives it from the drive's
  measured cache rule; see [cache reading](../drives/CACHE_READING.md#when-a-read-needs-clearing).
  The reader rounds it up to whole blocks. A drive whose repeated reads are
  always new reports zero, and the reader reads it block by block, as
  described above.
- **Extent.** A sweep reads ahead only through audio the caller announced with
  `planned`, which an extraction job sets to the range its track pass will
  read. Without it a sweep ends with the current `read` call. When less than
  two sweeps of audio remain, one sweep takes all of it, because a shorter
  remainder would need the cache cleared for its second reading.
- **Commands that fail.** When the drive fails a second command of a sweep,
  not counting a failed cache clearing, the reader reports the sweep before it
  goes on. The rest of the sweep can then be read at a lower speed.
- **A block that fails.** The reader rereads it; see
  [Rereading together](#rereading-together). It keeps the sweep's reads of the
  undamaged blocks after it and uses them when their turn comes.
- **After unconfirmed audio.** A swept command repeats the last two sectors of
  the block before it. When that block ended without confirmed audio, the
  reader drops the repeated sectors and delivers the next block without the
  continuity comparison, as it does when reading block by block.
- **A caller that reads elsewhere.** The reader discards the reads the sweep
  made for blocks the caller did not ask for next.
- **With C2.** One read of each block is one sweep. A first read cannot come
  from the cache of an earlier one, so it needs no clearing either.

The reader asks for cache handling on every command and counts a response that
is not fresh as no read. The drive session decides from the commands it has
issued whether a command needs the cache cleared first.

## Rereading together

Damage rarely affects one block. When the reader rereads a block, it also
rereads the blocks ahead of it in the sweep whose ordinary reads failed. One
pass reads every block that is still open once, and sixteen passes make a
round. Each block gets the same sixteen reads per round and the same vote as it
would alone. Only the cost changes. Repeating one command needs the drive's
cache cleared before every repeat. A pass needs it cleared once, because that
one clearing read lies between every block and its earlier read.

- A block that a round settles takes no part in later rounds.
- A block whose reads fail three times in a row leaves the round. A drive can
  spend seconds on a read before it reports failure, and sixteen such reads
  per round produce no audio. A read that succeeds resets the count. Each
  later round tries the block again, at a lower speed when speed reduction is
  on.
- The audio before a block is final only when the block is delivered. For the
  block at hand, a vote that does not continue that audio settles nothing, as
  for a block reread alone. For a block reread ahead, the reader makes the
  comparison on delivery. If its chosen audio does not continue what precedes
  it, nothing it settled counts and the reader spends the remaining rounds on
  it. If those rounds fail too, the reader reports it as suspicious together
  with the block before it.
- For a block reread ahead, the reader looks for displaced reads in the audio
  the sweep holds before it.

## Unreadable blocks

A command fails as a whole when one of its sectors cannot be read, so one such
sector would cost its block's twenty. The reader reads a block one sector at a
time in two cases. The first is when every one of its ordinary reads failed,
since the same command would fail again and rereading it only spends the
drive's timeout. The second is when its last rereading round ended with three
failed reads in a row.

- The reader reads each sector like a block of its own: the ordinary reads,
  then rounds of rereads with the same early stop. It rereads the damaged
  sectors of the block in turn, as it does the damaged blocks of a sweep.
- A sector's command repeats no sectors before it, because a command that also
  covered a damaged neighbour would fail again. The reader therefore does not
  compare the sectors of a split block with the audio before them, and does
  not measure displaced reads among them.
- The reader delivers only the sectors that could not be read as silence and
  reports only them as suspicious. `reread_ranges` still names the whole block.
- The reader never reads a drive without accurate stream this way. A sector on
  its own has no audio before it to be aligned to. On such a drive the reader
  delivers a block whose reads keep failing whole as suspicious, as Exact Audio
  Copy does.
- Three sectors in a row that cannot be read end the attempt. The damage then
  covers more than a single sector, and reading on would spend the drive's
  timeout on every sector that is left. On a physical drive, one such block
  took six minutes before this limit existed. The reader delivers everything
  from the first of the three to the end of the block as silence and reports
  it as suspicious, including audio after them that might have been readable.
- A drive that rejects commands of the size it advertises fails every block's
  commands, so the reader reads it this way throughout. The result is correct
  and slow.
- The drive speed is lowered before each round of a sector, as for a block, so
  a sector gets rounds at lower speeds than its block did.

On a physical drive with a 512-sector cache rule, eight minutes on a damaged
track covered 31 blocks with a clearing read before every reread. Those
clearing reads took 86% of the time. Reread together, the same eight minutes
covered 237 blocks, and clearing took 6%. Most of the remaining time then goes
to the drive's own timeout on reads it cannot make, about six seconds each.

## The vote

`select_audio` receives the reads of one round and their C2 flags.

- **Voters.** When more than half of the reads differ from one reference read
  in fewer than one byte in 44, only that group votes. The others returned
  audio from another position. Without such a group every read votes. On each
  frame, the vote leaves out reads the drive flagged with C2 while at least six
  unflagged voters remain.
- **Confirmed frame.** A stereo frame is confirmed when at least six reads vote
  and at least `voters // 2 + 2` of the voters return one value, which is 10
  of 16.
- **Flagged support.** When flagged reads vote because fewer than six
  unflagged ones remain, a value that flagged reads return is confirmed only if
  the unflagged voters alone would confirm it: at least six of them, with the
  same majority among them. Otherwise the frame keeps the value and stays
  unconfirmed. It stays open for the next round, and the reader reports it as
  a suspicious position only if no round confirms it. A drive that cannot
  correct a frame conceals it, typically as the mean of its neighbours, and
  can return the same concealment on most reads. Its C2 flags are then the
  only sign of the concealment, which is why this rule is strict. Without C2
  nothing distinguishes a repeated concealment from the audio, and the vote
  confirms it.
- **Other frames.** Each byte takes the value with that same majority. The
  vote assembles a byte without one bit by bit, and a set bit wins an even
  split. The reader writes such a frame and reports it as suspicious, even when
  every byte had a majority.

## Where Test and Copy differ

Test & Copy compares the two passes by their CRCs. To show where they
differ, each pass also keeps a 16-byte BLAKE2b digest of the audio it delivered
to its output in every block of 20 sectors, the reader's block size, counted
from sector zero of the disc (`core/extraction/block_digests.py`). These blocks
are fixed on the disc and addressed by source frames, for two reasons. The
reader's own blocks begin wherever a read begins and are shorter on a drive
with short commands. A file's frames move with the offset correction and the
gap policy.

When a track's Copy completes, the job compares Copy's blocks with Test's. It
records blocks whose digests differ in `TrackResult.test_copy_differences`,
merges adjacent ones, and reports them in the log's OpenAudioCopy section, the
manifest and the extraction summary. As in EAC, a difference is not a
suspicious position and does not set the log's error flag. The whole-track
mismatch still keeps the disc in the drive when it is set to eject after
reading.

## Continuity

Reads that agree with each other can still be wrong. A drive that loses its
position returns the same displaced audio on every command. The two repeated
sectors show this. A vote whose repeated sectors differ from the audio
delivered before settles nothing. When a block is still out of step after its
rounds are spent, the reader reports it as suspicious in full, together with
the block before it, because nothing shows which of the two the drive read from
the wrong position.

The reader does not compare the block after suspicious audio with that audio.

## Drives without accurate stream

A drive without accurate stream begins each command some stereo frames before
or after the position it was asked for. Two reads of the same sectors then
differ although both are right. With `SecureSettings.align_reads`, which
[drive detection](../drives/DETECTION.md) sets for such a drive, the reader
aligns every command before it compares the command's audio. `alignment.py`
holds the search, and the reader issues the commands.

- **Guard sectors.** A command reads two sectors before the audio it is to
  deliver and two after it, as far as the readable audio goes. A block of 20
  sectors with its two repeated sectors is a command of 26. Blocks are smaller
  where the drive's command limit leaves less room. The reader keeps seven
  sectors free for repeated and guard sectors, so a drive that accepts fewer
  than eight per command cannot be read this way.
- **Known audio.** The reader looks for the two repeated sectors in what the
  command returned, in this order: where they should lie, then one and two
  whole sectors either way, then frame by frame up to 570 frames each way. At
  each distance it tries the later place before the earlier one. A match must
  be exact over all 1,176 frames. The reader cuts the command's audio out where
  it found them.
- **No exact match.** The reader then takes the place within 127 frames at
  which the fewest bytes differ. When the known audio is dependable, it first
  issues the command up to three times. Such a read never passes as clean,
  because the ordinary pass still requires the repeated sectors to equal the
  delivered audio byte for byte.
- **Each pass on its own.** In a sweep, the reader aligns a block's command to
  the end of the same pass's read of the block before. It aligns the first
  block of a sweep to the audio delivered last. It compares the two readings
  only after aligning each.
- **Rereads.** The reader aligns each of the sixteen rereads of a round to the
  audio delivered before the block, once and without repeating. It aligns a
  block reread ahead to what the block before it holds so far, and compares it
  with the delivered audio when its turn comes, as described under Rereading
  together.
- **After suspicious audio.** The reader keeps the last two delivered sectors
  for alignment whatever their state. It aligns the next block's commands to
  them by nearest match and without repeats, since wrong frames in them cannot
  match. Continuity is still only confirmed against confirmed audio.
- **At the edges.** Where no guard sector can be read, a command that began
  late gets its first frames from the known audio. A command that lacks audio
  it should deliver counts as no read.

### Taking a position

Where no usable audio precedes a block, nothing shows where its audio lies.
This happens at the start of a pass, after audio that could not be read, and
after silence. Silence, or any one value repeated, matches equally at every
shift.

The reader then reads the block's command once with three sectors after its
audio, and sixteen more times as trial reads. It compares each trial with the
first read, up to 580 frames either way. The comparison uses the two sectors
that begin one sector after the sector in which the audio first changes, or
one sector where the read ends too soon for two. The reader takes the rounded
mean of the sixteen distances as the position, and a trial that is not found
counts as zero. It aligns the block's ordinary reads and rereads to the audio
at that position.

A block whose first read changes nowhere up to one sector past its audio needs
no position. The reader compares it as it was read, and that first read is the
first of its ordinary reads. Two reads therefore still confirm leading
silence. Exact Audio Copy delivers it from one read.

The position is the mean of the trial reads. It is not a measurement of the
disc. On a drive whose commands begin late on average, the reader delivers all
audio that much later, like a read offset. After silence inside a track the
reader takes the position again, so the silence can come out a few frames
longer or shorter than it is. The read report records every position.

### From one pass to the next

Each track pass has its own reader. The extraction job keeps what the readers
of the last two passes delivered last, three sectors each. A pass that begins
where one of them ended, or one sector before, is aligned to that audio and
takes no position. When that audio was confirmed and the pass begins exactly at
its end, the reader also compares the pass's first block with it. The job keeps
two passes so that in Test & Copy the copy of a track continues from the track
before it, as its test did.

The extraction job keeps every position taken in its drive session, with the
audio at it. A later pass that needs a position for the same sectors aligns
its commands to that audio and reads no trials. Test and Copy of a track that
begins after silence therefore deliver the same samples. Two means of sixteen
trials could lie a few frames apart and fail the comparison of the two passes.
The read report says whether a position came from the pass's own trial reads
or was used again.

Going on from an earlier pass is Exact Audio Copy's "Synchronize between
tracks", on OAC Options → Extraction and ticked by default. Unticked, every
pass takes its own position or uses one taken for the same sectors. Exact Audio
Copy reads two sectors beyond the end of a track and keeps them for an
extraction that begins there. Here the next pass repeats the last two sectors
of the previous one, as every block does within a pass. Exact Audio Copy takes
a position for a track that begins after silence on every extraction. Here only
the track's first pass in a drive session takes one.

### Checksum context and Burst mode

AccurateRip's search for other pressings needs up to 2,939 frames before and
after a track. Plain commands read them beside the track's own reads. With
aligned reads, one command reads each side together with delivered audio next
to it. Two sectors of that audio are looked for in the command, as the reader
looks for known audio, and the context is cut out where they lie exactly.
Normally these are the two sectors next to the context. Where the delivered
audio is silent there, they are taken as far as one command reaches. For the
context before the track they start where the audio first changes after the
context. For the context after the track they end where the audio last changes
before the context.

Context that cannot be placed this way is not used. That covers a failed
command, audio that was not found, and silence between the delivered audio and
the context longer than one command reaches. The pressing offsets that need
the context are then reported as not checked. That makes the search partial
and records no mismatch. Context read from a shifted command without placing
it would give wrong pressing checksums.

Burst mode reads with plain commands and aligns nothing, as Exact Audio Copy's
Burst mode does. That includes its checksum context.

## Read modes

Drive Options → Extraction Method offers EAC's four modes under its headings.

- **Secure** (Secure modes) is the reader above, with the drive's features.
- **Paranoid** (Secure modes) is EAC's oldest secure mode. It uses the same
  reader, lines up every read as on a drive without accurate stream, and
  leaves C2 unused. It reads each block twice in a row and makes no long
  sweeps. Its own **Disable CD-ROM drive cache** decides whether the cache is
  cleared before the second reading. On a drive that caches audio it must be
  ticked, or both readings could come from the cache. The cache is cleared
  only before the second reading, because the first asks for audio the drive
  has not yet returned. One clearing per block makes this mode slow on such a
  drive. On one USB drive it read at about a third of real time. Like Secure
  mode it needs Detect Read Features first. Its log has `Track quality`.
- **Fast** (Synchronized modes) is EAC's jitter-corrected mode, in
  `core/extraction/synchronized.py`. Each command reads a 20-sector block with
  the two sectors before it and guard sectors. Fast mode lines the command up
  with the audio delivered before it by the same search as above. It issues a
  command that does not hold that audio exactly again, three times in all.
  After that it places the command's audio at the nearest match and reports
  the block as a `Timing problem`, which counts as an error as in EAC. With
  Synchronize between tracks, a track that begins where the track before it
  ended is lined up with that track's last two sectors, so the two join
  without a pop or a gap. Any other track's first block has nothing before
  it, and Fast mode takes it where the drive delivered it. On a drive without
  accurate stream such a track is continuous but may lie a few frames from
  its address as a whole. Fast mode reads nothing twice for comparison.
- **Burst** (Burst modes) uses plain reads and lines up or compares nothing.

As in EAC, ticking "Make use of C2 pointers" ticks Accurate Stream and keeps
it ticked. C2 is read only with Accurate Stream.

## Displaced reads

A drive that loses its place returns intact audio from another position. After
each round the reader looks for every read's audio in what it has delivered:
the last 48 sectors and, when the vote continues them, the block being reread.
A read is displaced when at least two of its sectors occur exactly once in that
audio, at the same distance from where they were requested. A sector that
matches its own position by the vote's one-in-44 rule is in place. Silence or a
steady tone identifies no position. The measurement selects no audio and
changes no vote.

`RecoveryReport.displaced_reads` holds the distances for each reread block, in
stereo frames, negative for earlier audio. The reader measures them against the
audio it delivered. When most reads of a block skipped the same way, the
delivered audio is the displaced audio, and the recorded reads are the correct
ones, with the opposite sign.

### Skipped turns

Audio lies along one spiral read at constant linear velocity, so one turn holds
about 5,300 frames at the start of a disc and about 13,000 at the end of an
80-minute one. `disc_turns.py` bounds the turn at a sector from the limits of
IEC 60908, widened for longer discs: 1.1 to 1.4 m/s, a pitch of 1.4 to 1.7 µm
and a program area that begins at 24.5 to 25 mm. A displacement of one, two or
three times a length in that range is a whole number of turns. It means the
pickup crossed to a neighbouring turn of the spiral. A drive that only
positions its audio stream inaccurately strays by a fraction of a turn.

The reads are counted over a damaged stretch, which is a run of neighbouring
blocks that all had to be reread. A stretch is reported when at least three of
its rereads were displaced by whole turns and imply the same turn length within
2%. The job then adds one notice per track. The extraction window shows it, and
the job writes it to the log as a `Warning:` line and to the manifest:

```text
Track 19: 78 reads between 0:00:16 and 0:01:08 returned audio from one turn of
the disc away. The drive keeps jumping across the disc's spiral there, which
points to a scratch or dirt on the disc at that spot. Cleaning the disc or
another drive may read it better.
```

The stretch places the evidence at one spot on the disc. A defect makes the
pickup jump wherever the defect lies. On a physical drive that showed as one or
two displaced reads in each of sixty neighbouring blocks, never three in one. A
drive that settles in the wrong place after a seek also returns audio from a
turn or two away. Those are single reads on audio that otherwise reads fine,
and they never form a stretch.

The reads and the distance are measurements. The cause is an inference. A
defect on the disc is the usual reason a pickup jumps at one spot on every
pass, but a drive with weak tracking jumps where a better one does not. The
notice does not change a track's result. Skipped reads that were outvoted leave
it `Copy OK`.

The bounds were checked against one physical disc. On a scratched 80-minute
pressing, reads near sector 331,177 were displaced by 12,924 to 13,050 frames
and once by 25,908. The range there is 11,466 to 14,371 frames a turn. A later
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
- `alignment`: only when the commands were aligned. It holds the number of
  commands whose audio began away from their address, with the smallest and
  largest distance in frames, negative for earlier audio. It also holds
  commands whose known audio was found nowhere, and commands that lacked audio
  at an edge. It holds every position taken, with its sector, the trial
  distances and their mean, and whether it came from this pass's trial reads,
  from the audio an earlier pass delivered, or from the position an earlier
  pass took. Finally it holds the suspicious ranges that were reported for
  staying out of step.

The extraction log lists each suspicious range as `Suspicious position` and
ends such a track with `Copy finished`, where an undamaged track has
`Copy OK`; see [extraction logs](EXTRACTION_LOGS.md). The manifest keeps the
exact frames. The CTDB repair workflow receives the ranges as hints; see
[CTDB repair](../verification/CTDB_REPAIR.md).

Reads can agree and still be wrong. The reader delivers a value the drive
returns wrongly on most reads as confirmed. AccurateRip and CTDB compare the
result with other copies of the disc.

Gap analysis and offset calibration use the same reader. They treat a result
with suspicious ranges as inconclusive.

## Callbacks

- `progress` receives a `RecoveryProgress` after every rereading command and at
  the end of a reread block. Ordinary reads report nothing.
- `observe` receives a `ReadObservation` after the ordinary pass and after each
  round. A block reread ahead reports what those rounds left in place of its
  ordinary pass, so it is never reported as about to be reread when it is
  not. A sector read on its own reports like a block. A block read sector by
  sector then reports once more, settled, with the frames delivered as
  suspicious. When two commands of a sweep's ordinary reads fail and the
  sweep has commands left, the sweep is reported as a whole before it goes
  on, and once more when its reads are made. Each observation says whether
  its reads were all made since the last speed change. `observe` returns
  whether it changed the speed. [Drive speed control](../drives/SPEED.md) and
  the skip-on-error policy act on it before the next command.
- `effort` receives the planned and actual sectors requested for each block.

## Relation to Exact Audio Copy

At the drive, the reading follows Exact Audio Copy 1.8's secure mode: rounds
of 16 rereads, one, three or five rounds by **Error recovery quality**, and on
a drive without accurate stream, commands that repeat sectors before their
audio. OpenAudioCopy judges the reads of a round its own way, as described
above. It excludes reads more than one byte in 44 from the group. Each stereo
frame then needs a majority, and the vote decides bytes and bits only for
frames that remain suspicious. A majority that needs reads flagged by C2 is
kept but suspicious, and the reader compares the two repeated sectors with the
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
| No aligned mode uses C2 | The same. C2 is not used with aligned reads, and the reader refuses the combination |
| Near the end of the readable audio the four guard sectors are all read before the command's audio | Guard sectors are read only where they exist, and a command that lacks audio is no read |
| A command that does not hold the known audio is always issued three times | Only when the known audio is dependable: confirmed audio, the same pass's own reads, or a position from trials |
| A reading stops at the first command that cannot be aligned and the stretch is read again once | The block is reread in rounds like any other |
| A position is taken only at the start of an extraction, from 27-sector reads with 500 sectors read elsewhere between them | Wherever no usable audio precedes a block, from reads of the block's own command; the drive session clears the cache as for any repeated command |
| Leading silent sectors are delivered from one read | They are read twice and compared |
| The two sectors after a track are read for the next extraction | The next pass repeats the last two delivered sectors; the last two passes are kept |
| Each extraction takes its own position after silence | A later pass in the same drive session uses the position an earlier one took for the same sectors |
| The log does not say how far commands were shifted | It is recorded in the read report |

## Limits

- On a drive without accurate stream the sample position comes from the mean
  of sixteen reads wherever one is taken. Passes in one drive session share
  it, but two extractions each take their own. Their audio can then lie a few
  frames apart, and their checksums differ, although neither read is wrong.
  Only comparison with another copy of the disc shows which position is
  right.
- A command that begins more than 570 frames from its address is aligned only
  when it is a whole sector or two off. Any other such command is reported as
  suspicious positions.
- Audio that repeats with a period shorter than the drive's shifts is aligned
  to the nearest repetition, which can be the wrong one. The third guard
  sector covers audio that resumes after silence within two sectors of a
  block's end. A drive that strays more than a sector is not covered.
- Taking a position costs seventeen commands of a whole block, each of which
  needs the cache cleared on a drive that caches audio.
- On a drive without accurate stream, two kinds of pressing offset are not
  checked. These are the later offsets of a track that ends in silence longer
  than one command can read with its context, and the earlier offsets of a
  track that begins with such silence. Burst mode is read without alignment.
- A block is the unit of rereading, and of reporting unless its commands fail
  outright. When damage returns wrong audio from a command that succeeds, the
  frames that no vote settled stay suspicious wherever they lie in the block.
- A sector that cannot be read still costs its failed reads: the block's
  ordinary reads, then the sector's own and three rereads per round, each as
  long as the drive takes to give up. A block that cannot be read at all costs
  its ordinary reads and three sectors.
- Reads that drop or repeat samples at varying positions can agree with each
  other after the last such position. Within a single block only AccurateRip
  and CTDB show this. Across blocks the continuity check reports it.
- A sweep holds its reads in memory until their blocks are delivered: two
  readings of up to two sweep lengths. At the largest cache rule detection can
  save, 8,192 sectors, that is about 160 MB while the two readings differ.
- Progress advances a sweep at a time on a drive that caches audio.
- A track shorter than a sweep, and the first block of each track after the
  checksum context read before it, still cost one clearing read.
- A single damaged block is still reread with a clearing read before each of
  its rereads, because no other block is reread with it.
- A drive that fails a read after a long internal timeout spends that time on
  every reread of an unreadable block.
- Displaced reads are measured only while a block is reread, and only against
  audio already delivered. The reader does not locate audio from beyond the
  block, the usual result of a jump forward, or a jump back of more than 48
  sectors.
- With C2 enabled, a single ordinary read that skipped part way, carries no C2
  flag and still begins with the preceding block's audio is delivered as read.
  The next block then fails the continuity check.

## Validation

`tests/secure_reading/` checks the vote and the reader against scripted
virtual-drive faults with independently authored audio. The
[virtual disc](../development/VIRTUAL_DISC.md) scenarios run complete jobs.
Neither compares the result with Exact Audio Copy on a physical drive, and
that comparison has not been made.
