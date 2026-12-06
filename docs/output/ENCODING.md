# Encoding and output presets

Compressed track and image commands produce FLAC, MP3, ALAC, Opus, or any
format a [command-line encoder](#command-line-encoders) writes, through the
reading, sample-correction, gap, recovery and checksum pipeline. Every enabled
output preset receives the same extracted PCM.
[Test & Copy](../extraction/TEST_COPY.md) performs its test pass before this
handoff; encoders receive only copy-pass PCM. WAV retention is an explicit
setting. The AccurateRip result covers the track PCM used for verification and
does not depend on the output codec.

## Responsibilities

| Module | Owns |
| --- | --- |
| `core/models/encoding.py` | Immutable codec settings, presets and metadata |
| `preferences/output_presets.py` | Native CFG representation |
| `importing/eac/encoding.py` | One-way translation of recognized EAC settings |
| `encoding/adapter.py` | Codec interface and encoder identity |
| `images.py` | Shared bounded image inspection and typed image properties |
| `encoding/input.py` | Codec-independent metadata preparation and preset inclusion policy |
| `encoding/flac.py` | Typed FLAC arguments and final decoded-PCM validation |
| `core/encoding/command_line.py` | EAC's placeholders, condition sections and older forms |
| `core/encoding/command_templates.py` | Starting command lines for common encoders |
| `encoding/command.py` | Running a command-line encoder on a temporary WAV file |
| `core/encoding/extra_options.py` | Additional options for built-in presets |
| `encoding/native_commands.py` | A built-in preset's command line and its copy |
| `application/encoder_test.py` | Test Encoder on a few seconds of sample music |
| `encoding/process.py`, `windows_job.py` | Bounded I/O, timeouts, cancellation and descendant lifetime |
| `encoding/queue.py` | Scheduling, immutable snapshots, source consumers and retry |
| `encoding/plan.py` | File-oriented output geometry, presets and per-file metadata |
| `encoding/planning.py` | Disc extraction plan projection into encoder inputs |
| `core/planning/output_paths.py` | Output sets, their folders, logs and refused collisions |
| `encoding/batch.py` | Mapping planned files to each preset's folder, tags and CUEs |
| `core/jobs/runner.py` | Extraction, output handoff and aggregate job results |
| `ui/settings/outputs.py` | Staged preset editing and executable selection |
| `ui/workflows/compression_queue.py` | Queue state, pause, cancellation and retry |

The queue selects an adapter through `adapter_for` and leaves codec flags to
the adapter. FLAC, MP3, ALAC, Opus and plain WAV are implemented. Adapters
return a measured `CodecValidation`. The queue stores it before publication,
and it survives retries. FLAC/ALAC/WAV prove PCM equality; MP3 validates its
structure, gapless length, planned settings, metadata and complete decoded
audio. Lossy output never claims PCM equality.
See [MP3 integration](MP3.md) and [ALAC/Opus integration](ALAC_OPUS.md).

The batch consumes `EncodingPlan`, independent of optical-drive settings.
Extraction and repair project their plans through `encoding/planning.py`;
[CUE splitting](../tools/CUE_SPLITTING.md) supplies file-derived geometry and tags directly.
All three reuse the same source-file ownership, adapter validation, queue and retry
workflow. Track and individual-index CUEs wait for every referenced encoded file.

Adapters receive `EncoderMetadata`, with ordered tag values and an ordered tuple
of `PreparedArtwork` containing original bytes, `ImageInfo`, picture role and
description. Shared preparation applies the preset's tag/artwork switches and
inspects the image bytes. JPEG, PNG, BMP, GIF and WebP artwork is embedded in
its own format; preparation never converts or replaces the library image.
UI/download selection keeps its separate JPEG/PNG policy. Each codec implements
`validate_metadata` for its destination constraints. The batch prepares and
validates metadata before opening the audio source, and the queue repeats
preparation and validation for each immutable encoding attempt. Preparation
does not decode disabled artwork or require it to be usable.
Disc extraction passes the complete native artwork collection, including back
covers and booklets. Editing or removing the displayed front cover changes only
front-cover images. Library images have no descriptions, so extraction assigns
distinct role labels, numbering repeated roles, for both FLAC and ID3 output.
Native metadata and shared inspection accept images up to 32 MiB, matching the
library model. The 16 MiB selection/download limit and each codec's metadata
block limits still apply at the steps that check them.

[Standalone conversion](../tools/FILE_CONVERSION.md) admits read-only
`AudioFileInput` requests directly to this queue. Each attempt decodes to owned
temporary PCM; retained-source cleanup never touches the original inputs. The
request carries metadata loss warnings, and the conversion receipt keeps them.

## Built-in presets: command line and additional options

Each built-in FLAC, MP3, ALAC and Opus preset shows the **Command line** its
bundled encoder runs, with `%source%` for the extracted audio and `%dest%` for
the new file. The line comes from the same function the encoder uses, so it
always matches what runs. It shows OAC's raw input options, since the encoder
reads the extracted audio directly. For FLAC it also shows where the tag and
artwork arguments go; OAC tags MP3, ALAC and Opus files after encoding.

**Additional options** go after OAC's own (for example `-e -p` for FLAC or
`-q 0` for LAME). Double quotes group an option with spaces. OAC still decodes
the file and checks it against the extracted audio, so an option that changes
the audio fails the check. Saving the preset refuses the options OAC sets
itself: the input format, the files, decoding modes, the tags and artwork, and
what the preset's own controls choose, such as FLAC's compression level or
LAME's bitrate (`core/encoding/extra_options.py`). The preset saves the options,
and they appear in the log's "Additional command line options".

**Copy as command-line encoder…** adds a command-line encoder with the same
program, its quality options and the additional options. The copy reads a WAV
file, so it leaves out OAC's raw input options, and the encoder's template
passes the tags through placeholders. As with any command-line encoder, OAC
does not decode or check its files.

## Command-line encoders

Besides the fixed presets, **Add preset → Command-line encoder…** runs any
encoder program, as EAC's External Compression does (`CommandSettings`, codec
`command`):

- **Parameter passing scheme** fills in the extension and command line for a
  current encoder: LAME, oggenc, opusenc, FLAC, WavPack, Monkey's Audio, qaac,
  fdkaac, Musepack, TAK, or User Defined. Both stay editable. Choosing another
  scheme after editing the command line asks first, as EAC does.
- **Use file extension** names the files (1 to 7 letters or digits).
- **Additional command-line options** is the command line, with EAC's
  placeholders: `%source%`, `%dest%`, `%original%`, `%title%`, `%artist%`,
  `%composer%`, `%albumtitle%`, `%albumartist%`, `%albumcomposer%`,
  `%albuminterpret%`, `%year%`, `%genre%`, `%comment%`, `%cddbid%`,
  `%tracknr%` (`%tracknr1%`, `%tracknr2%`, `%tracknr3%`), `%numtracks%`,
  `%cdnumber%`, `%totalcds%`, `%trackcrc%` (the track's Copy CRC),
  `%bitrate%`, `%coverfile%`, `%lyrics%` (the track's lyrics) and
  `%lyricsfile%` (a UTF-8 text file holding them, where EAC writes the Windows
  code page), and `%%` for a percent sign. OAC uses the text between two
  `%ishigh%`, `%islow%`, `%hascover%`, `%haslyrics%` or `%crcenabled%`
  markers only when that condition holds. Inside several open sections, it
  uses the text when any of them holds. Placeholders ignore case. Saving the
  preset refuses an unknown placeholder, a lone `%` or a section left open. It
  also refuses a command line without `%dest%`, since OAC looks for the file
  there. Import rewrites EAC's older two-letter forms (`%s`, `%d`, `%t`…), as
  EAC rewrites them.
- **Bit rate**, **High quality / Low quality** and **Use CRC check** only give
  `%bitrate%`, `%ishigh%`/`%islow%` and `%crcenabled%` their values.
- **Check for external programs return code** makes a nonzero exit code fail
  the file, and the message shows the command line used. Without it, a missing
  or empty file at `%dest%` still fails.
- **Test encoder** compresses five seconds of two quiet tones with EAC's
  sample information (ABBA, "Dancing Queen") and shows the command line, the
  encoder's output, its return code and the average bitrate. The user can take
  the bitrate over into the preset.

OAC splits the command line into arguments before putting values in and
starts the program without a shell. A title with spaces, quotes or a leading
dash therefore stays one argument and is never read as an option. Double
quotes group text, as in EAC, and OAC does not pass them on. EAC replaces
double quotes in values with apostrophes for its single command string; OAC
keeps them, because it never reparses a command string.

As EAC does, OAC writes the audio to a temporary WAV file (`%source%`), and the
cover image to a temporary file (`%coverfile%`) when **Pass the cover image** is
on. The program writes `%dest%` in the encoding working folder; the queue then
publishes it like any other output. By the owner's choice, the exit code is
the only check. OAC does not decode the file or add tags to it, and the file
has no `CodecValidation`. The log says so in its OpenAudioCopy section, and
`conversion.log` says so for each file. OAC offers no ReplayGain here, since
nothing reads the file back. De-emphasis works, because OAC writes the
corrected audio before the encoder runs.

Placeholder values come from the extraction plan: the track's title, artist
and composer (the album's for an image or range), the numbering shown in the
main window, and the album fields used for naming. Conversions and CUE
splitting take them from the source file's tags. On Windows the program must
be an `.exe`.

EAC profile import keeps User Defined encoders with their command line,
extension, bit rate, quality, CRC and return-code settings. EAC's LAME, Ogg
Vorbis and Monkey's Audio schemes build their command lines inside EAC, so
they become OAC's template for that encoder, with a note to review it. A FLAC
command line the native FLAC preset reproduces exactly still becomes the native
preset, as does LAME at a constant bitrate with no options. Import leaves out
schemes with no current encoder (Xing, VQF, RealAudio and so on) and adds a
note. Import reports EAC's "Add ID3 tag" after compression without importing
it.

**OAC → Profiles → Import Profile...** reviews a profile before saving it.
**Settings** lists each imported value beside the current one. **Output
presets** lists the encoders the profile brings (name, encoder, options or
command line, program, folder) and says which presets they replace; untick
**Import these output presets** to keep the current ones. **Drives** assigns
saved drive settings. **Notes** lists each note once, grouped as *Needs your
review*, *Imported differently from EAC* and *Not imported*, with the EAC
settings it covers under it; long lists of omitted settings stay folded.

## Runtime and validation

`vendor/flac-runtime` builds unmodified reference FLAC 1.5.0 from a local archive
with the published SHA-256. Platform wheels include the tools and upstream
licenses. The runtime source distribution includes that archive and its build
recipe. OAC downloads no encoder at runtime. A selected executable must be an
absolute path to reference FLAC 1.4 or newer. The plan records its version and
binary SHA-256, and each attempt checks the executable identity before use.

Process arguments are separate strings, with no shell or command-template
expansion. UTF-8 tag files preserve quotes, newlines and Unicode. The adapters
embed artwork bytes unchanged, read the output metadata back and compare it to
the plan. FLAC's image-format autodetection is limited, so the FLAC adapter
passes an explicit picture MIME type, dimensions, color depth and palette size.
It checks the 24-bit picture-block size limit and verifies these properties and
the embedded bytes.
The pinned decoder streams the final FLAC into the native PCM checksum calculator;
format, sample count, CRC-32 and SHA-256 must match the extracted PCM. Validation
uses the pinned decoder even when a user-selected executable performs encoding.

On POSIX an owned process group contains the encoder and ordinary descendants.
On Windows the process starts suspended, enters a kill-on-close Job Object, then
resumes. Failure to establish ownership aborts the attempt. Reader threads drain
stdout/stderr concurrently; diagnostic buffers are bounded and decoded audio is
streamed. The Windows SDK ABI check includes the Job Object structures. Only a
run on Windows validates the Windows runtime; cross-platform type checks do not.

## Output and failure handling

Metadata remains an ordered sequence of fields, including repeated values.
Album/title/artist and track-number fields come from the planned output. A track's
explicit composer replaces inherited composers; otherwise all inherited composers
survive. Other fields, including repeated GENRE and COMMENT values, pass through
unchanged. FLAC validation compares their multiplicities as well as their values.
Accepted [metadata and artwork](../metadata/METADATA.md) feed the same native tag and picture
requests. Repeated provider values and recording IDs survive track-level overlays;
resolved filenames are shared with WAV and CUE planning.

One to four encoding workers run at once. Backpressure limits pending PCM
source files to twice the worker count. The producer registers every consumer
of a source file before workers start. The queue deletes a completed source only
when all remaining consumers succeed. Failures and cancelled encodings retain audio in the job's
`.audio` directory. Retry checks its digest before use and does not reopen the
drive. Removing the last failed task explicitly discards its retained audio.

Managed disc extractions use an extraction-owned instance of the same queue.
Their restart point is **Tools → Saved Extractions**, which finishes submitted
encoder work from retained PCM through this pipeline. The separate
Compression Queue owns standalone conversions, splits and repairs; the two
workflows do not independently manage the same temporary files.

The first enabled preset writes beside the WAV files, in the album folder, with
the same names and its own extension, as EAC's primary encoder does. Each
additional preset writes there too, or in its own folder template, like EAC's
Additional Filename scheme; two presets may share a folder only with different
extensions, and planning refuses any path two output sets would both write
([Output folders](AUDIO_OUTPUT.md#output-folders)). **Keep WAV files beside the
encoded files** is EAC's *Delete WAV after compression* switched off. The queue
encodes and checks a temporary sibling file, then publishes it without
overwriting an existing file. Each folder has one CUE sheet, naming its first
preset's files. The queue publishes an image and its CUE as a group, and track
CUEs wait for all referenced files of that preset.
Their positions and EAC noncompliant arrangements are unchanged; filenames use
`.flac` with the conventional `FILE ... WAVE` CUE declaration. Whether a player
plays compressed CUE audio depends on the player.

A CUE or bookkeeping failure shows as a failure even when the audio itself was
published. Retry validates the published audio and repeats finalization without
replacing it. One failed preset does not hide another preset's valid output.
Cancellation preserves earlier published files and removes staged partial
output. Retry does not offer partial audio that failed during extraction.

The manifest describes the extraction run and its initial encoding outcome.
The [encoding JSON document](../architecture/JSON_FORMATS.md#encoding-and-conversion) in
`.audio/encoding.json` contains a `tasks` array. Each task leads with source,
destination, codec and validation. `source`, `settings` and `encoder` describe
the input and the actual conversion, without copying the queue request. The
document records current queue attempts, encoder identities and errors. The
private SQLite queue supports recovery after restart, as described below.
Retained PCM and immutable artwork survive app exit; the diagnostic JSON does
not repeat the artwork.

## Checks

`tests/encoding/` exercises actual FLAC encoding/decoding, exact Unicode tags and
artwork, selected executables, independent FFmpeg decoding when available,
truncated/wrong PCM rejection, multiple outputs, cancellation, process descendants,
failed-output retry, CUE finalization, profile import and Qt command integration.
Pipeline tests cover gaps, offsets, secure reads, images and AccurateRip. The
package check installs all three wheels outside the checkout and performs an
encoded-image extraction. CI is configured for macOS, Linux and Windows.

Milestone validation passed 1,285 tests on macOS and in Linux Docker, with Ruff,
formatting, Pyrefly and a clean installed-wheel check. Windows-target Pyrefly
also passed; native Windows execution remains unverified. Two independent
reviewers added regression coverage for profile import, UI validation, queue
ownership, CUE rollback/retry and batch lifetime; their confirmed findings were fixed.

References: [FLAC CLI](https://xiph.org/flac/documentation_tools_flac.html),
[pinned release](https://github.com/xiph/flac/releases/tag/1.5.0),
[Windows Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects),
[psutil resume](https://psutil.io/7.2/#psutil.Process.resume),
[compressed CUE playback](https://kodi.wiki/view/Cue_sheets).

## Durable queue and restart recovery

The desktop keeps `encoding.sqlite3` alongside its application settings. The
virtual workspace has its own queue database beside its isolated library. Neither
belongs to the imported CD database. A held OS file lock allows one process to own
each queue. SQLite transactions use full synchronization, and the queue flushes
complete staged files before publication. This recovers from an interrupted
process. It does not protect against failing hardware or filesystems that
ignore flushes.

`WorkspaceServices` owns the desktop's standalone queues together with their
extraction catalogs. Conversion, splitting, recording and result tools use the
selected queue. The extraction worker bridge owns no queue. Switching
workspaces waits for active work, and shutdown suspends every opened workspace's
queue before waiting for workers and closing the services. Durable extraction
jobs continue to own their private encoding queues inside `ExtractionTasks`.

`encoding/model.py` owns immutable requests. `store.py` persists batches, source
ownership, requests, attempts, artwork assets and publication intentions. The
closed record codec admits only the declared native record types; it does not
load Python objects or import types named by stored data. The store
deduplicates artwork in SQLite; PCM stays in shared working files. Repeated
metadata values remain separate, ordered values.

Queue requests and encoding reports call the encoder input `source`; staged raw
PCM uses `PcmInput`. These private development records use the current type and
field names. The queue rejects older queue records and keeps no compatibility
aliases for them. Finish or discard pending jobs in their original build before
changing these record types. Profile and CD-library formats stay the same.

`queue.py` is the application-facing service and worker scheduler. `attempt.py`
runs the adapters. `pcm_files.py` tracks completed source files and handles
cleanup; `publication.py` reconciles staged and final files by where they are
and their SHA-256. `completion.py` resolves persisted CUE dependencies,
`maintenance.py` recovers unfinished cleanup independently of encoder state, and
`outputs/replacement.py` journals extraction, repair and tag commits, including
its backups of replaced files and appended log. Producers register their batch
before writing PCM and record every consumer together before starting workers.
Repair encoders wait until their final replacement is prepared.

After restart, standalone encoding tasks wait for **Resume** in the Compression
Queue Control Center. Extraction encoding belongs to **Saved Extractions**, which
resumes complete submitted encoder work without opening the drive. Resume
rechecks complete PCM against its saved digest. Changed encoders require an
explicit new attempt; previous attempt identities remain recorded. A missing or
replaced output location stays unavailable, and the queue does not recreate it
elsewhere. Neither the queue nor
[Saved Extractions](../extraction/RESUMABLE_EXTRACTION.md) resumes partial
optical reads or opens an optical drive; an extraction that stopped while
reading has to start again.

A valid publication intention can finish a file group after an interruption, even
when a file was moved into place before its completion record was committed. The
queue adopts a file at the destination as the job's own only when its staged
name is gone and its content has the recorded SHA-256. It never adopts a file on
a name match alone, or matching content beside a staged file that still exists.
The queue checks completed outputs again before satisfying CUE/repair
dependencies or releasing shared PCM. Missing or changed dependencies remain
visible failures. Discard checks all selected source and working-directory
ownership before deleting pending publication files. A refused ownership check preserves both queue entries and
their resume inputs. Discarding a pending repair operates on that entire batch and
restores any already-replaced originals first. Both error rollback and explicit
discard move a backup back only when it holds the recorded original content.
Anything else under a backup's name stops the rollback, which leaves it
untouched.

The original extraction log and manifest describe the original reads and initial
encoding outcome. Resuming encoders does not rewrite Test/Copy, AccurateRip or
CTDB read results. A completed repair appends its separately identified outcome
and replaces the output set; it never claims another successful drive read.
`.audio/encoding.json` is a best-effort diagnostic snapshot. Recovery does not
read it, and old diagnostic JSON cannot restore a queue.

The restart tests terminate child processes during encoding, validation,
publication, task completion and cleanup. They also exercise multiple presets,
late CUE publication, changed/deleted dependencies, replaced PCM, unavailable
volumes and repair commits interrupted between file replacements. The
virtual-drive and splitting tests use the same service and adapters.

Startup reconciles completed repair cleanup, even if every encoding attempt was
already settled before the process exited. Cleanup checks the final files and
ownership of all retained sources before deleting working audio or staging.
Explicit discard also cleans a committed repair interrupted before task
settlement; automatic cleanup still waits for the workers to settle. Failures
appear as **Cleanup needs attention**, and the user can retry them separately.
The queue deletes shared sources one at a time. Pending repair reports record
their preparation time and do not label it as completion, since encoding may
resume later.

Restart-recovery validation passed the full 3,474-test macOS suite and 184 Linux
encoding/CTDB repair tests on the final cleanup implementation. Ruff, formatting,
native Pyrefly and Windows-target Pyrefly passed. Two independent reviewers checked
process-exit recovery, refused discard, shared sources and interrupted rollback;
their confirmed findings have regression coverage and are fixed. Native Windows
execution and power-loss behavior remain untested.

## CD de-emphasis

An output preset can apply 50/15 µs de-emphasis to flagged samples after source
validation and before encoding. The same step applies to all five codecs and
survives queue restart. Original presets keep the read PCM; corrected outputs
record their processing separately from Test/Copy and database verification.
See [Pre-emphasis](../extraction/PRE_EMPHASIS.md) for flags, mixed images and
file-boundary behavior.
