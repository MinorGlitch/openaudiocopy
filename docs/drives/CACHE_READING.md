# Cache-aware hardware reads

The shared hardware layer can apply cache settings before the
secure reader acquires audio. Native adapters own only device discovery,
identity and I/O. Platform adapters do no rereading or voting.
[Drive detection](DETECTION.md)
measures capabilities, saves per-drive results and applies them directly. The
separate read-behavior probe only observes.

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
drive is connected. It leaves out the port, the system's device path and the
operating-system build; see [Drive detection](DETECTION.md). Linux obtains
revision and connection from sysfs, macOS from IORegistry's Product Revision
Level and Physical Interconnect, and Windows from `STORAGE_DEVICE_DESCRIPTOR`.
Missing firmware leaves the complete identity unavailable. The Windows adapter
validates descriptor offsets, lengths and string termination before it uses the
returned identity. OAC checks the identity again when a session opens. A
firmware or transport change invalidates the loaded drive and its configuration.

`HardwareService` discovers and loads devices without a qualification catalog.
`HardwareDrive.with_cache_rule(rule)` directly configures the loaded drive's
reading strategy. The returned immutable drive keeps the original identity,
media snapshot and shared device lock. Passing `None` restores native
capabilities. The rule is executable configuration and does not mean that
detection ran. Tests provide settings derived from their simulated source.

[Drive detection](DETECTION.md) measures caching and accurate-stream
behavior and whether the drive returns C2 pointers. Saved results belong to the
identity of the drive, its firmware and its read path. Reading uses those
results unless the user changed a feature box. OAC saves such choices apart from
the results. Two rules differ from the measured value, and OAC labels them as
such. Reading raises a measured eviction extent below 512 sectors to 512,
because a bound that is too small would let a cached answer pass for a second
read. An inconclusive cache test yields an assumed rule of 512 sectors, so that
secure reading can still run. Inconclusive results grant nothing else. There is
no approval list, and imported profiles do not become measured results.

A disc must have room for the clearing window beside a read. On a disc shorter
than the window, OAC refuses a read that needs clearing.

## When a read needs clearing

A displacement rule says that reading its eviction extent of consecutive audio
sectors removes what the drive cached before. An ordinary audio read removes it
as well as a clearing window does. Each hardware session therefore keeps a
`ReadHistory` of its audio commands. Before a read that asks for cache handling,
the session reads a clearing window only when the history cannot show that the
drive has dropped the audio:

- **New session.** The cache may hold audio from before the session. Every read
  needs clearing until the session has read one full eviction extent of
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
  beyond it repeats that command's last sectors on purpose. The history judges
  only the audio it adds. The secure reader's two repeated sectors are such
  repeated audio. They compare positions and never count as one of two
  independent reads. The guard sectors of a command on a
  [drive without accurate stream](../extraction/SECURE_EXTRACTION.md#drives-without-accurate-stream)
  are repeated audio too, since such a command repeats six sectors of the
  command before it. The sweep length needs no allowance for them
  (`tests/hardware/test_read_history.py`).
- **Interruptions.** A failed audio or clearing command, a speed change, and
  any subchannel, metadata, tray or position command end the stretch in
  progress. What was read before them still counts if it was long enough.

A stretch is a run of commands that each begin after the start and no later
than the end of the one before, and extend it. The history records clearing
windows like any other reads, so it judges the read after a needed window by
the same rule.

`configured_info` turns the rule into `DriveInfo.fresh_sweep_sectors`: twice
the eviction extent plus read-ahead, plus three commands of the largest size.
In a stretch that long, read twice in succession, every command of the second
reading is separated from its first reading by a full eviction extent, either
in the rest of the first reading or in the start of the second. The
[secure reader](../extraction/SECURE_EXTRACTION.md#sweeps) orders its ordinary reads this
way, so on healthy audio the session clears the cache once at its start and
where a track is shorter than a sweep.

`tests/hardware/test_read_history.py` covers these rules, including a randomized
run against a least-recently-used sector cache that labels every physical read.
`tests/demo/test_cache_sweeps.py` covers complete virtual rips.

## Executable rules

An **uncached** rule configures the read path for independent audio
without additional commands. A **displacement** rule states that reading a
given number of distinct consecutive audio sectors evicts earlier target
audio under every allowed command split. Its read-ahead bound applies in both
directions. The caller must determine an eviction bound. A cache capacity
guessed from a timing threshold is not enough. The executor assumes no FIFO or
LRU policy.

Displacement planning merges adjacent audio tracks, excludes data tracks and
unrepresented holes, and protects the entire target plus the read-ahead margin.
It selects one contiguous window entirely before or after that protected range.
Commands advance through that window and respect both native and configured
request limits. Clearing uses its own transfer size, independent of the audio
request. A small audio request does not split a healthy clearing window into
tiny commands. A failed clearing command constrains packet size only in clearing
windows that overlap it. An audio failure alone does not change clearing size.
The total window is bounded to 8,192 sectors, and one command is at most 64
sectors. If no safe window exists, the planner raises an explicit
unsupported-range error before any displacement I/O. Short discs or large
protected ranges can reach this limit even when cache handling is configured.

The session checks every displacement command for exact audio length and media
identity. The requested acquisition follows only after the complete sequence
succeeds. Cancellation, a short response, read failure or media replacement
grants no freshness and no acquisition ID. A clearing sequence that stopped
part way is too short to count, so the next read starts it again. A completed
window still counts when only the target command after it failed. The retry
returns audio the drive has read since, so it needs no second window. The
session keeps no cache-cleared flag and judges each read anew from the recorded
commands.

`CachePlanner` owns the session's record of clearing windows and the choice of
the next one. Detection and probes use fresh planners for their independent
trial geometry. OAC does not save planner state.

Only complete, validated clearing sequences add readable coverage. Adjacent and
overlapping coverage merges into ranges, so many nearly identical successful
windows cannot displace an older readable area. A retryable clearing failure
removes only its affected range, and other readable portions stay available.
Recent failures and disjoint readable ranges are each bounded to 64 records. New
or extended readable ranges count as the most recent. At the bound, the planner
drops the oldest disjoint ranges. Small-packet success does not erase an
overlapping failure's packet-size restriction.

The planner first finds the nearest complete window on either side of the
protected target. Where either overlaps a known failed transfer, it also
considers the nearest complete window on either side within retained readable
coverage. All candidates must fit current audio regions, the full target and
read-ahead margin, direction, eviction extent and native and configured limits.
The planner prefers larger usable packets. At equal packet size it prefers known
readable alternatives, then the window before the target, then the shorter
distance. A window that ends where the target begins lets the drive read on into
the target without a seek. The planner uses the window after the target at the
start of the audio and when a failure reduced the packet size before it. This
order gives the default location when no usable timing comparison exists.

The same planner records elapsed time for each command in a completed clearing
sequence. It keeps a cost map of at most 64 sector intervals, so a slow readable
subrange stays distinguishable from its faster neighbors. New observations
replace overlapping costs. At the bound, the planner merges similar adjacent
intervals and keeps the slower rate. A merge never spans an unknown gap. When no
adjacent pair remains, the planner drops the oldest disjoint intervals. Failures
remove affected cost coverage. A speed change clears timing history and keeps
readability and failure evidence.

Once the default window has complete measured coverage, the planner also
compares full windows inside retained readable areas. It takes candidate starts
from interval boundaries and the current legal range limits and does not search
the disc sector by sector. An alternative must avoid retained failures and have
complete timing coverage. Its estimated saving must exceed the duration of the
fastest observed first clearing command. That allowance for relocation keeps
small timing differences from moving the window. It is a cost heuristic and
does not bound seek time. The comparison adds no absolute slowness threshold,
drive-specific constant, hidden probe or additional read.

Measurements include native command latency, including seeks, and can vary with
packet size, automatic drive speed, cache state and media behavior. Estimates do
not predict physical elapsed time. An unmeasured default window stays the
default until it is read. The planner never treats unmeasured audio as free.
Selected windows still use the full validated eviction extent and the normal
packet limit. Slow success alone never shrinks packets or changes timeouts,
freshness or PCM acceptance.

If no readable alternative avoids the failed area, the planner falls back to the
existing bounded packet adaptation. A failed multi-sector transfer halves the
allowed packet size in overlapping clearing windows. A failed one-sector command
excludes that sector. Reductions stay local. A genuine transfer-size limit still
converges without the planner trying every disc location at an unusable size. A
target-audio failure does not change clearing history. A failed clearing command
is never repeated as issued. The same acquisition asks the planner again and
reads another complete window, up to three windows.

Readable coverage only hints at a location. It says nothing about PCM
correctness or saved freshness. A plan may select a full window inside merged
coverage from several earlier completed sequences. The session must read and
validate that entire new contiguous window again. No successful prefixes, cached
audio or prior clearing results can establish freshness for a later
acquisition. Cancellation, incomplete sequences, media changes and protocol
errors cannot add readable coverage or admit fresh target audio.
The virtual workspace tests exercise the ordinary unreadable-sector scenario and
recurring speed-sensitive faults on both sides of healthy requested audio. A slow
readable-region scenario exercises timing-based relocation through the same session.

For a drive configured for displacement, ordinary reads without cache handling
stay nonfresh. Secure extraction requires cache handling and rejects a disabled
setting before opening the extraction session. C2 support is a separate native
capability, and cache configuration never grants it. The secure reader counts
its own commands, including one whose cache preparation failed. It does not
count individual displacement commands or their discarded PCM.

When the third window of one acquisition also fails with a read error or
timeout, the acquisition raises `CachePreparationError` with the original error
code and the failed command's start and count. The secure reader counts it in
`RecoveryReport.read_errors` like any other failed command, and no response
takes part in a comparison or vote.

The `openaudiocopy.devices.hardware.acquisition` logger emits structured DEBUG
records for native command start and return, with cache or audio purpose,
sector, count, C2 format, response bytes and elapsed seconds. Failures include
the native error code at WARNING level. The logger also reports cache response
validation failures. A return event means only that the native call returned;
audio validation and the secure reader's comparison come later. With this logger
enabled in a diagnostic file, the log shows the active command during a stall,
and OAC sends no extra drive commands for it.
A `cache_plan` DEBUG event records the target, chosen clearing window, command
count, whether the whole location lies in retained readable coverage and
`estimated_clearing_seconds` when full timing coverage exists. A fresh read
with no such event before it is one the session's history showed to need no
clearing.

An `audio_validated` event records the actual acquisition ID, freshness,
`acquisition_seconds` and `c2_marked_frames` after length, media and freshness
validation. Missing C2 gives null, never an invented zero-error result. The time
of a read that needed a clearing window includes that window. These fields allow
total-cost and response-quality comparisons. They do not select audio or prove
that a cache-location change caused a quality difference.

## Read-behavior probe

Choose **EAC → Load Audio CD → Inspect read behavior**. The worker loads the
current geometry and observes initial reads, immediate repeats and reads after a
bounded displacement candidate. It reports elapsed session-read time and PCM
agreement. Session-read time includes media checks, so it measures more than
drive latency. The probe reports a missing safe displacement window explicitly.

The default candidate is 500 sectors, with three rounds. The API accepts bounded
alternatives and permits at most five rounds. The probe is an observation
experiment, separate from detection. The report keeps hashes and timings and no
audio. Identical audio and fast repeats alone cannot establish cache eviction.
Cached repeatable errors can also agree. OAC neither saves nor submits a report
automatically.

## References and validation

EAC's commands to the drive follow this pattern. In secure mode it reads up to
25 packets of 20 sectors, reads them again and compares the two readings, with
no clearing read between them. To clear the cache it reads twenty 25-sector
commands from the given sector onward, or the 500 sectors before it near the
end of the audio, and ignores read failures. With the drive set as caching, it
clears the cache before each of sixteen rereads. OpenAudioCopy takes the order
of reads from this pattern. It sizes the clearing reads from the measured rule;
EAC uses a constant 500 sectors.
[libcdio-paranoia](https://github.com/libcdio/libcdio-paranoia/blob/master/lib/paranoia/paranoia.c)
provides another reference for cache handling.
[Microsoft's descriptor format](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddstor/ns-ntddstor-_storage_device_descriptor)
supplies the Windows product and firmware layout. The installed Apple SDK
supplies the IORegistry property name. Existing OS I/O and header checks still
apply.

Deterministic tests exercise an independent LRU sector cache with stale corrupted
audio and read-ahead. They check exact recovered PCM against the fixed
AccurateRip fixtures, native Windows/Linux adapter integration, identity changes,
geometry exclusions, partial failures, cancellation and observation-only probes.
Passing those tests establishes software behavior under the declared model. It
does not validate a real drive's eviction bound or read-ahead behavior.
