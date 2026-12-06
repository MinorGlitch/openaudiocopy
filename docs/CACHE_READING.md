# Cache-aware hardware reads

The shared hardware layer can apply cache settings before the
secure reader acquires audio. Native adapters own only device discovery,
identity and I/O. No rereading or voting takes place in a platform adapter.
[Drive detection](DRIVE_DETECTION.md)
measures capabilities, saves per-drive results and applies them directly. The
separate read-behavior probe remains an observation tool.

## Responsibilities

| Module | Responsibility |
| --- | --- |
| `devices/hardware/capabilities.py` | Device/read-path identity and executable cache settings |
| `devices/hardware/cache.py` | CachePlanner owns bounded read evidence, measured costs and safe clearing plans |
| `devices/hardware/read_history.py` | Decide from the session's own commands whether a read needs clearing |
| `devices/hardware/acquisition.py` | Clear the cache when the history requires it and admit one fresh acquisition only after success |
| `devices/hardware/drive.py` | Apply cache settings, own sessions, check media and transfers, assign acquisition IDs |
| `devices/hardware/probe.py` | Observe repeated reads without changing settings |
| `ui/workflows/hardware.py` | Run the read-behavior probe on a background worker |

## Configuration and identity

`HardwareIdentity` binds the model, firmware, versioned transport and how the
drive is connected; it does not include the port, the system's device path or
the operating-system build (see [Drive detection](DRIVE_DETECTION.md)). Linux
obtains revision and connection from sysfs, macOS from IORegistry's Product
Revision Level and Physical Interconnect, and Windows from
`STORAGE_DEVICE_DESCRIPTOR`. Missing firmware leaves the complete identity unavailable.
Windows descriptor offsets, lengths and string termination are validated before
using the returned identity. Identities are checked again at session opening;
firmware or transport changes invalidate the loaded drive and its configuration.

`HardwareService` discovers and loads devices without a qualification catalog.
`HardwareDrive.with_cache_rule(rule)` directly configures the loaded drive's
reading strategy. The returned immutable drive retains the original identity,
media snapshot and shared device lock. Passing `None` restores native capabilities.
The rule is executable configuration, not a claim that detection has occurred.
Tests provide settings derived from their simulated source.

[Drive detection](DRIVE_DETECTION.md) measures caching and accurate-stream
behavior and whether the drive returns C2 pointers. Saved results are bound to drive/firmware/read-path
identity. Reading uses those results unless the user changed a feature box; such
choices are saved apart from the results. Two rules are not the measured value itself, and are labelled as
such. A measured eviction extent below 512 sectors is raised to 512 for
reading, because a bound that is too small would let a cached answer pass for
a second read. An inconclusive cache test yields an assumed rule of 512
sectors, so that secure reading is not blocked. Inconclusive results grant
nothing else. There is no approval list, and imported profiles do not become
measured results.

A disc must have room for the clearing window beside a read. On a disc shorter
than the window, a read that needs clearing is refused.

## When a read needs clearing

A displacement rule says that reading its eviction extent of consecutive audio
sectors removes what the drive cached before. Reading audio for its own sake
does that as well as a clearing window does. Each hardware session therefore
keeps a `ReadHistory` of its audio commands, and a read that asks for cache
handling is preceded by a clearing window only when the history cannot show
that the drive has dropped the audio:

- **New session.** The cache may hold audio from before the session. The first
  read is cleared, until the session has read one full eviction extent of
  consecutive sectors.
- **Audio never returned.** A read whose audio the session has not returned
  before needs no clearing. A clearing read returns nothing, so audio that only
  a clearing window touched counts as never returned.
- **Audio returned before.** The read needs no clearing when, since the last
  command that returned any of it, the session read a stretch of consecutive
  sectors at least one eviction extent long. Only the part of a stretch that
  lies outside the target and its read-ahead margin on both sides counts. Two
  shorter stretches do not add up.
- **Reading on.** A command that begins inside the preceding command and ends
  beyond it repeats that command's last sectors on purpose. Only the audio it
  adds is judged. The secure reader's two repeated sectors are such audio:
  they compare positions, and are never one of two independent reads. So are
  the guard sectors of a command on a
  [drive without accurate stream](SECURE_EXTRACTION.md#drives-without-accurate-stream),
  which repeats six sectors of the command before it. The sweep length needs
  no allowance for them (`tests/hardware/test_read_history.py`).
- **Interruptions.** A failed audio or clearing command, a speed change, and
  any subchannel, metadata, tray or position command end the stretch in
  progress. What was read before them still counts if it was long enough.

A stretch is a run of commands that each begin after the start and no later
than the end of the one before, and extend it. Clearing windows are recorded
like any other reads, so a window that was needed proves the read that follows
it by the same rule.

`configured_info` turns the rule into `DriveInfo.fresh_sweep_sectors`: twice
the eviction extent plus read-ahead, plus three commands of the largest size.
In a stretch that long, read twice in succession, every command of the second
reading is separated from its first reading by a full eviction extent, either
in the rest of the first reading or in the start of the second. The
[secure reader](SECURE_EXTRACTION.md#sweeps) orders its ordinary reads this
way, so on healthy audio the session clears the cache once at its start and
where a track is shorter than a sweep.

Tests: `tests/hardware/test_read_history.py`, including a randomized run
against a least-recently-used sector cache that labels every physical read,
and `tests/demo/test_cache_sweeps.py` for complete virtual rips.

## Executable rules

An **uncached** rule configures the read path for independent audio
without additional commands. A **displacement** rule specifies that reading a
specified number of distinct consecutive audio sectors evicts earlier target
audio under every allowed command split. Its read-ahead bound applies in both
directions. The caller must determine an eviction bound, not just a cache capacity
guessed from a timing threshold. The executor assumes no FIFO or LRU policy.

Displacement planning merges adjacent audio tracks, excludes data tracks and
unrepresented holes, and protects the entire target plus the read-ahead margin.
It selects one contiguous window entirely before or after that protected range.
Commands advance through that window and respect both native and configured
request limits. Clearing uses its own transfer size, independent of the audio
request. A small audio request does not split a healthy clearing window into
tiny commands. A failed clearing command constrains packet size only in clearing
windows that overlap it; an audio failure alone does not change clearing size.
The total window is bounded to 8,192 sectors; one command is at
most 64 sectors. No safe window means an explicit unsupported-range error before
any displacement I/O. Short discs or large protected ranges can encounter this
limit even when cache handling is configured.

Every displacement command is checked for exact audio length and media identity.
The requested acquisition follows only after the complete sequence succeeds.
Cancellation, a short response, read failure or media replacement grants no
freshness and no acquisition ID. A clearing sequence that stopped part way is
too short to count, so the next read starts it again. A window that was
completed keeps counting when only the target command after it failed: the
retry returns audio the drive has read since, and needs no second window.
There is no cache-cleared flag; each read is judged anew from the recorded
commands.

`CachePlanner` owns the session's record of clearing windows and the choice of
the next one. Detection and probes use fresh planners for their independent
trial geometry. Planner state is not saved.

Only complete, validated clearing sequences add readable coverage. Adjacent and
overlapping coverage merges into ranges, so many nearly identical successful
windows cannot displace an older readable area. A retryable clearing failure removes
only its affected range, leaving other readable portions available. Recent failures
and disjoint readable ranges are each bounded to 64 records. New or extended
readable ranges are most recent; oldest disjoint ranges are dropped at the bound.
Small-packet success does not erase an overlapping failure's packet-size restriction.

The planner first finds the nearest complete window on either side of the protected
target. Where either overlaps a known failed transfer, it also considers the nearest
complete window on either side within retained readable coverage. All candidates
must fit current audio regions, the full target and read-ahead margin, direction,
eviction extent and native/configured limits. Larger usable packets win first;
at equal packet size, known readable alternatives win, then the window before
the target, then distance. A window that ends where the target begins lets the
drive read on into the target without a seek. The window after the target is
used at the start of the audio and when a failure reduced the packet size
before it. This supplies the default location when there is no usable timing
comparison.

The same planner records elapsed time for each command in a completed clearing
sequence. It retains a spatial cost map of at most 64 intervals, so a slow readable
subrange stays distinguishable from its faster neighbors. New observations replace
overlapping costs. At the bound, similar adjacent intervals merge using the slower
rate; unknown gaps never merge. Oldest disjoint intervals are dropped when no
adjacent pair remains. Failures remove affected cost coverage. A speed change clears
timing history while retaining readability and failure evidence.

Once the default window has complete measured coverage, the planner also compares
full windows inside retained readable areas. Candidate starts come from interval
boundaries and the current legal range limits, not a sector-by-sector disc search.
An alternative must avoid retained failures and have complete timing coverage. Its
estimated saving must exceed the fastest observed first clearing-command duration,
an allowance for relocation that discourages small timing differences. This is a
cost heuristic, not a guaranteed seek bound. No absolute slowness threshold,
drive-specific constant, hidden probe or additional read is introduced.

Measurements include native command latency, including seeks, and can vary with
packet size, automatic drive speed, cache state and media behavior. Estimates do not
promise physical elapsed time. An unmeasured default remains the default until read;
unmeasured audio is never treated as free. Selected windows still use the full
validated eviction extent and the normal packet limit. Slow success alone never
shrinks packets or changes timeouts, freshness or PCM acceptance.

If no readable alternative avoids the failed area, the existing bounded packet
adaptation remains: a failed multi-sector transfer halves the allowed packet size
in overlapping clearing windows. A failed one-sector command excludes that sector.
Reductions remain local and genuine transfer-size limits still converge without
trying every disc location at an unusable size. A target-audio failure does not
change clearing history. A failed clearing command is never repeated as issued.
The same acquisition asks the planner again and reads another complete window,
up to three windows.

Readable coverage is a location hint, not PCM correctness or saved freshness.
A plan may select a full window inside merged coverage from several earlier
completed sequences. That entire new contiguous window must be read and validated
again. No successful prefixes, cached audio or prior clearing results can establish
freshness for a later acquisition. Cancellation, incomplete sequences, media changes
and protocol errors cannot add readable coverage or admit fresh target audio.
The virtual workspace tests exercise the ordinary unreadable-sector scenario and
recurring speed-sensitive faults on both sides of healthy requested audio. A slow
readable-region scenario exercises timing-based relocation through the same session.

For a drive configured for displacement, ordinary reads without cache handling remain
nonfresh. Secure extraction requires cache handling and rejects a disabled
setting before opening the extraction session. C2 support remains a separate
native capability; cache configuration never grants it. The secure reader counts
its own commands, including one whose cache preparation failed, not individual
displacement commands or their discarded PCM.

When the third window of one acquisition also fails with a read error or
timeout, the acquisition raises `CachePreparationError` with the original error
code and the failed command's start/count. The secure reader counts it in
`RecoveryReport.read_errors` like any other failed command: no response takes
part in a comparison or vote.

The `openaudiocopy.devices.hardware.acquisition` logger emits structured DEBUG
records for native command start and return, with cache/audio purpose, sector,
count, C2 format, response bytes and elapsed seconds. Failures include the native
error code at WARNING level. Cache response validation failures are also reported.
A return event means the native call returned, not that audio passed validation or
the secure reader's comparison. Enabling this logger in a diagnostic file reveals
the active command during a stall without issuing extra drive commands.
A `cache_plan` DEBUG event records the target, chosen clearing window, command
count, whether the whole location lies in retained readable coverage and
`estimated_clearing_seconds` when full timing coverage exists. A fresh read
with no such event before it is one the session's history showed to need no
clearing.

An `audio_validated` event records the actual acquisition ID, freshness,
`acquisition_seconds` and `c2_marked_frames` after length, media and freshness
validation. Missing C2 produces null rather than a fabricated zero-error result.
The time of a read that needed a clearing window includes that window. These
fields support total-cost and response-quality comparison; they do not select
audio or prove that a cache-location change caused a quality difference.

## Read-behavior probe

Choose **EAC → Load Audio CD → Inspect read behavior**. The worker loads the
current geometry and observes initial reads, immediate repeats and reads after a
bounded displacement candidate. It reports elapsed session-read time and PCM
agreement. Session-read time includes media checks, so it is not a pure drive
latency measurement. A missing safe displacement window is reported explicitly.

The default candidate is 500 sectors, with three rounds. The API accepts bounded
alternatives and permits at most five rounds. This is an observation experiment,
not a detection workflow. The report retains hashes and timings, not audio.
Identical audio and fast repeats alone cannot establish cache eviction; cached
repeatable errors can also agree. No report is automatically persisted or submitted.

## References and validation

The commands EAC sends to the drive show its pattern. In secure mode it reads
up to 25 packets of 20 sectors, reads them again and compares the two readings,
with no clearing read between them. To clear the cache it reads twenty
25-sector commands from the given sector onward, or the 500 sectors before it
near the end of the audio, ignoring read failures. With the drive set as
caching, it clears the cache before each of sixteen rereads. OpenAudioCopy
takes the order of reads from this pattern and sizes them from the measured
rule instead of the constant 500.
[libcdio-paranoia](https://github.com/libcdio/libcdio-paranoia/blob/master/lib/paranoia/paranoia.c)
provides another reference for cache handling.
[Microsoft's descriptor format](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddstor/ns-ntddstor-_storage_device_descriptor)
supplies the Windows product/firmware layout. The installed Apple SDK supplies
the IORegistry property name. Existing OS I/O and header checks remain
applicable.

Deterministic tests exercise an independent LRU sector cache with stale corrupted
audio and read-ahead. They check exact recovered PCM against the fixed
AccurateRip fixtures, native Windows/Linux adapter integration, identity changes,
geometry exclusions, partial failures, cancellation and observation-only probes.
Passing those tests establishes software behavior under the declared model. It
does not validate a real drive's eviction bound or read-ahead behavior.
