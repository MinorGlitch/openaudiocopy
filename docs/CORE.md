# Core architecture

The core extracts addressed PCM from a virtual disc, corrects sample offsets,
assigns declared gaps, writes WAV files and compares track checksums
against an immutable AccurateRip response from online lookup, cache or a local file. Secure mode adds repeated
independent reads, a vote between rereads, a continuity check and C2 filtering. It is independent of Qt.
The application uses its own audio engine and portable native extensions.

## Module responsibilities

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `core/models` | Disc, index, unit, checksum and verification values | Immutable geometry and typed addresses/counts; output integrity and database verification remain separate |
| `core/planning` | Freeze selection, settings, filenames and sample ranges | Disc order survives table sorting; output, track verification and available audio have separate extents |
| `core/devices.py` | Addressed sector reads | Exclusive session, stable media identity, exact byte count, read IDs and fresh-read status, optional C2 maps and cancellation |
| `devices/virtual.py` | Generated or supplied PCM and deterministic faults | No recovery or verification policy in the device adapter |
| `devices/hardware/` | Shared hardware session rules and native adapters | OS calls isolated; exact lengths, media generations and explicit capabilities |
| `core/extraction/sequential.py` | Validate device responses | Reject wrong addresses, media changes and short reads |
| `core/extraction/secure/` | Repeated reads, rereading rounds, the vote and the continuity check | Bounded rounds, fresh reads only, audio always delivered, explicit suspicious ranges |
| `core/extraction/samples.py` | Map corrected frames onto sector reads | Exact trimming, bounded blocks and explicit missing-sample flags |
| `core/extraction/stream.py` | Route corrected blocks | Output receives its gap-selected span; AccurateRip receives its verification span |
| `core/pcm` | Streaming checksum calculations | CRC-32, SHA-256 and AccurateRip v1/v2 independent of buffer boundaries |
| `core/verification/accuraterip` | Disc identity, response parsing, offset calculation and matching | One immutable snapshot per job; networking stays in external adapters |
| `application/extraction_tasks` | Own start, publication, history, cleanup and finishing interrupted encoding | One catalog and operation guard; final events follow publication; reading is never resumed |
| `core/jobs` | Acquire and render audio and construct native results | Single-use job, progress/cancellation, partial results, run identity and exact checksum coverage |
| `core/jobs/progress.py` | Own extraction progress and completion events | One sequence from preparation through completion; measured coverage, throttling and settled pass results |
| `outputs` | Spool, WAV publication, manifests and reports | No overwrite; output payload reread before publication; incomplete work cleaned |
| `encoding` | Codec adapters, process management and output queue | Typed immutable requests, final decoded PCM checks, shared source ownership and retry without rereading |
| `metadata`, `application/metadata.py` | Explicit candidate selection and native saves | No geometry changes; repeated tags and external IDs survive acceptance |
| `external` | Provider-specific mapping and shared HTTP/cache | Bounded cancellable retrieval; native records cross adapter boundaries |
| `ui/engine_bridge.py` | Background worker and UI delivery | GUI thread renders events; the worker owns I/O; shutdown waits for cancellation |
| `ui/workspace_services.py` | Workspace queue and extraction-catalog lifetimes | One service pair per directory; selection waits for active work; shutdown cancels all work before closing services |
| `ui/extraction_controller.py` | Fresh extraction, finishing saved extractions and result windows | One launch and presentation path; deferred callbacks retain the operation's service context |

One sector contains 588 stereo sample frames, or 2352 bytes. A stereo frame is
four bytes of signed 16-bit little-endian audio at 44,100 Hz. Addresses, counts
and sample corrections are distinct types. Sample ranges are half-open.

[Metadata, artwork and naming](METADATA.md) describes local-first lookup,
provider boundaries, native persistence and shared WAV/FLAC/CUE name resolution.

## Sample correction and gap selection

Positive correction reads later source frames; negative correction reads earlier
ones. Reads may cross adjacent audio tracks, including tracks not selected for
output. They stop at data tracks, undeclared holes and the declared audio bounds.
Optional bounded [edge reads](OVERREADING.md) can extend the observed audio
when the selected drive and medium return the needed samples.

`DiscTrack.start` is INDEX 01. Declared INDEX 00 and additional indices do not
change the TOC fingerprint. The full layout determines gap ownership:

- Append to previous keeps INDEX 01 through the track's TOC end.
- Leave out stops at the following track's INDEX 00.
- Append to next starts at the current track's INDEX 00 and stops at the
  following track's INDEX 00.

Hardware TOCs mark each track's pregap and higher indices unknown. Portable
[layout discovery](DISC_LAYOUT.md) fills them from addressed subchannels.
Gap-dependent selection requires the relevant boundaries, independently of
unselected tracks. Session lead-outs bound audio used for verification; readable regions
exclude data pregaps and intersession holes. Virtual sources supply declared gaps.

The AccurateRip checksum span remains INDEX 01 through TOC end for every
policy. The reader consumes the union of output and verification spans when
AccurateRip is enabled. Consequently, changing output gap policy does not
silently change verification. First/last checksum flags come from the full
audio TOC, not the selected subset.

Unavailable output samples either fail extraction or become explicit silence,
according to the plan. Missing verification-only context makes that verification
incomplete without failing otherwise available output. Read errors and short
reads fail sequential extraction; secure mode rereads the block and reports audio
it could not confirm as suspicious.
Media changes always fail. No device error is hidden as boundary padding.
Manifests and reports retain the missing output intervals.

## Secure reading

The plan selects sequential or secure reading beneath the same sample-correction
pipeline. The secure reader admits only fresh reads. A block is delivered after
two identical reads, or one read without C2 flags when C2 is enabled, that
continue the audio delivered before it. Any other outcome starts rounds of 16
rereads that vote on each stereo frame, with 1, 3, 5 or 8 rounds per block
according to quality. Frames no round confirms are delivered with the last
vote's values and reported as suspicious ranges; read damage does not fail the
track. Cancellation retains an incomplete result and publishes no unfinished
audio.

Reports distinguish read agreement from database verification. Identical wrong
reads can agree while AccurateRip mismatches. See [secure extraction](SECURE_EXTRACTION.md)
for module ownership, the vote, the continuity check, freshness
requirements and limits.

## Progress and completion

`ExtractionProgress` is the sole owner of `JobProgress` construction, sequence
numbers, throttling and work counters. Application preparation and the extraction
engine share the same owner. Direct engine callers supply an owner when they
need events; there is no separate callback implementation in the runner.

Readers report measured frame coverage and rereading progress. Every track and
pass starts with its own empty measurements.
Skipping scheduled work advances the work counter without claiming that skipped
frames were read. Rereading progress never establishes completed output.

The runner emits read results at one batch boundary, after the read scope and
batch-wide skip or failure handling settle. Connected outputs therefore cannot
emit provisional results and then duplicate them during skip handling. The final
measurement bypasses throttling, including on failure or cancellation. An
automatically skipped pass with no reads reports zero measured coverage.

File changes, the start of rereading and the end of each reread block remain visible
through throttling. The application owner emits the final job event once from the published result,
after output validation, cleanup and reporting. The acquisition engine does not
emit completion or write final reports. Observer exceptions do not change the
extraction outcome.

## Checksums and offline verification

CRC-32/ISO-HDLC and SHA-256 cover every delivered output byte, including explicit
padding, without DSP. The CRC calculation agrees with the Test and Copy CRCs in
EAC's logs. Historical imported CRCs still need known coverage and definitions
before they can be compared. See [checksum definitions](EAC_CHECKSUMS.md).

AccurateRip v1/v2 use offset-corrected track PCM with one-based track-relative
weights. The first audio track skips 2939 frames, retaining weight 2940. The
last audio track skips its final 2940 frames. Both rules apply to a single-track
disc. The window must be nonempty and fully observed to verify. Missing samples
outside this window remain reported even if AccurateRip succeeds.

The UI's **Load AccurateRip data…** button selects a local binary response before
extraction. The worker reads at most 16 MiB, validates every complete block and
retains a SHA-256 identity. A truncated response is rejected in full. The second
stored CRC is an offset-search checksum, not a v2 result. Both calculated
versions match against the primary record checksum.

| Result | Meaning |
| --- | --- |
| Verified | Complete checksum window and at least one equal record with positive confidence |
| Mismatched | Complete window, confirmed records exist, neither version matches |
| Absent | No confirmed records for this disc/track and no matching unconfirmed value |
| Incomplete | Missing/empty checksum window, unusable response, or only an unconfirmed matching value |
| Not run | AccurateRip disabled or no response selected |

A calculated zero is valid, including for nonsilent PCM. A record with both zero
CRC and zero confidence is a placeholder. Positive-confidence zero matches are
accepted at the plan's fixed correction. Zero-confidence records cannot hide a
later confirmed match. Confidence is the maximum count reported by one matching
record per checksum version; duplicates and versions are never summed.

[Offset calibration](ONLINE_VERIFICATION.md) excludes zero-checksum matches as
a basis for choosing an offset. Ordinary fixed
correction verification has no compatibility toggle or sentinel restriction.

Complete computed v1/v2 values enter the native `ChecksumResult` model with
verification purpose, run identity and exact hashed coverage. They remain
available without a selected database. They do not by themselves establish a
verified rip. Incomplete computations do not create usable checksum results.

## Jobs, output and UI

The immutable plan captures selected track identity, effective read correction,
gap policy, boundary policy, reading strategy, recovery settings and AccurateRip selection. The extraction dialog
can choose or clear the response file until Start; controls then freeze. Settings
edits cannot alter the running job. Progress includes any verification-only reads;
rereads are reported separately without inflating planned audio work.

[Test, Copy and Test & Copy](TEST_COPY.md) share one read-pass implementation.
Test-only reads discard audio; copy passes feed the existing output pipeline.

Each job creates a private attempt folder and consumes an immutable mapping
from source ranges to output files. It processes tracks in bounded blocks and
spools PCM per output file. Track files and audio images use the same reader,
sample correction and verification pipeline. WAV writing and a reopened payload
check must succeed before publication. A finished file is moved to its final
name, which must be free; the move is a rename on the same filesystem, so the
file appears whole or not at all.
See [audio images and CUE export](AUDIO_OUTPUT.md) for file mappings, gap
arrangements, reference comparisons and publication rules.

All application extraction calls use the same saved-task owner, including direct
headless calls and the results window. The owner checks destination availability
before reading and publishes validated outputs, the log and manifest through
`outputs/replacement.py`. The candidate result becomes the committed result only
after the journal completes. Start, resume, reconciliation and discard share one
operation guard; the catalog lock excludes other instances.

A rip may go into an album folder that already exists, for example a Copy
after a Test-only run or one more track of an album. Before any read, the job
is refused if a file it would write is already there (audio, CUE sheet,
or playlist), and the message names that file; no audio file is replaced.
Without an album-folder template the files go straight into the chosen
folder, as EAC writes them; no folder is made for the job.

The log is named as EAC names it, and the name is fixed rather than taken
from the naming templates: `<album artist> - <album title>.log` for tracks
(`Unknown Artist - Unknown Title.log` without metadata), and the audio file's
own name for an image or a range. A log that is already there gets the new
report added after a 60-hyphen separator. The manifest lies beside the log
under the same name with `.json` and lists every rip of the folder; a file of
that name that is not such a manifest stops the rip before reading. Working
files are staged in `.work-<job>`.

EAC's log name is established from real EAC rips; that EAC appends to an
existing log is assumed from logs holding several reports and has not been
confirmed.

Publication uses nothing but renames within the output volume, so it works on
filesystems without hard links such as exFAT and FAT32. An interrupted job is
finished from where its files are: a staged name disappears only when the file
reaches its destination, and a file is recognised as the job's own by its
recorded SHA-256, never by inode. A replaced file's original first moves to a
backup in the staging folder and the new file then takes its name; between
the two moves the name is free, and a job interrupted there continues or
restores from the backup. Windows refuses a rename onto a taken name; on
other systems the name is checked just before the rename. Inode numbers are
still used to check that a private working folder or retained PCM file was not
swapped, which has not been tested on FAT filesystems.

The manifest records the plan, structured results, missing output intervals,
response identity, recovery results and terminal state. Cleanup and manifest failures are reported.
The persistent encoding queue can resume unfinished encodings and reconcile
interrupted output publication after restart. Incomplete optical reads are not
resumed; that extraction is started again. [Saved
Extractions](RESUMABLE_EXTRACTION.md) finishes encoding, publication and cleanup
of audio that was fully read. Power-loss durability depends on the filesystem and
hardware.
[Encoding](ENCODING.md#durable-queue-and-restart-recovery) describes retained PCM,
publication recovery and discard behavior.

The UI displays the actual Copy CRC and per-track AccurateRip status. The results
report separates local file integrity, recovery, database matches and missing source audio.
A match verifies only its checksum window. It does not confirm that every
sample came from a physical disc or that secure recovery ran.

## Validation

Portable tests compare exact WAV bytes, offsets around sector boundaries,
cross-track reads, all gap policies, selected subsets and several read sizes.
They cover missing samples inside/outside checksum windows, malformed responses,
record permutations, nonsilent zero checksums, native checksum persistence,
monotonic progress and real worker/UI result delivery. Existing tests retain
failure, cancellation, cleanup, collision and Qt-independence coverage.
`tests/secure_reading/` adds differing and flagged reads, evenly split votes,
unreadable blocks, repeatable audio from another position, cached responses and
changed media.

Fixed v1/v2 values and disc IDs cover full audio TOCs, mixed audio/data TOCs and
two synthetic discs. See the [fixture guide](../tests/fixtures/accuraterip/README.md)
for the generated PCM recipes and expected results.

`scripts/check.py` runs Ruff, formatting, Pyrefly and the complete test suite in
parallel; `check.py lint` and `check.py test` run one part.
`scripts/check_package.py` installs the built wheels outside the checkout, runs
a headless extraction with offline verification, then checks Qt and import
integration. `scripts/render_core.py` captures a real synthetic extraction with
verification into `docs/screenshots/core-*.png` using temporary preferences and
outputs.

Use `scripts/check.py` for the configured offscreen checks. Packaging smoke tests
perform installed-wheel secure extraction and offline verification without Qt
in the headless import path. Three existing Pyrefly warnings remain in the
import/library code: missing psutil stubs, a redundant UnicodeError handler and
an Iterator-annotated context manager. Windows execution, native Linux
window-manager behavior and physical-drive behavior remain unverified.

## Remaining milestones

The [hardware core](HARDWARE.md) provides shared session rules and native macOS,
Windows and Linux sequential-reading adapters. Shared cache handling accepts
per-drive settings directly. [Capability detection and persistence](DRIVE_DETECTION.md)
apply saved results to the reading strategy. [Drive-offset configuration and online
AccurateRip](ONLINE_VERIFICATION.md) now supply corrections and verification data.
[Disc-layout discovery](DISC_LAYOUT.md) now supplies pregaps, higher indices and
explicit session geometry. Physical validation remains deferred. Cross-pressing
verification and additional codecs remain separate work. Normalization, silence
trimming and catalog fades are implemented in the shared processing pipeline.
[CTDB verification](CTDB.md) uses the offset-corrected program stream for whole-disc
track/image extraction, with independent per-pass results. Verified FLAC
track/image encoding, native output presets and the compression queue are connected.

Optional [drive-speed control](DRIVE_SPEED.md) uses session-scoped preparation,
slowdown while a block is reread, gradual acceleration and restoration. Native commands do not alter
cache handling or fresh-read status.
