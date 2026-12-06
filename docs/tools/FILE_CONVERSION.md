# Standalone audio-file conversion

**Tools → Compress WAVs** accepts WAV, FLAC, MP3, ALAC/M4A and Opus files.
Choose an output folder and one or all enabled presets, review the input/output
list, then press **Convert**. **Tools → Decompress** accepts FLAC, MP3, ALAC and
Opus and writes WAV. Both commands work without a loaded disc. The source
format is currently stereo 44.1 kHz, 16-bit PCM, the same as the rest of the
file-processing core. Unsupported formats fail before any work is queued.

The default name keeps the input basename, subject to the existing portable
filename rules. Optional naming uses OAC Options' folder/track templates and
each file's metadata. Missing track numbers remain unknown, and selecting files
does not assign new track numbers. Conversion does not apply extraction
normalization, silence trimming, drive offsets or gap policies.

Each operation creates a new `Converted audio-<id>` directory. Preset
identifiers separate the output folders. Conversion never overwrites an
existing file. Codec settings and user-selected encoder executables are the same
typed presets that extraction uses. WAV uses the native writer through the same
validation and publication lifecycle. MP3 uses typed LAME presets. See
[MP3 integration](../output/MP3.md) for its input limits, ID3 metadata and the
separate lossy validation result.

## Metadata

FLAC output keeps ordered repeated tag values and every supported embedded
picture, with its role and description. Display strings and filename templates
do not replace native tags. Native tag names are printable text, and each codec
adapter validates its destination's syntax. The FLAC reader accepts comment
names according to
[RFC 9639 §8.6](https://www.rfc-editor.org/rfc/rfc9639.html#section-8.6),
including spaces and punctuation, and compares names case-insensitively.
Re-encoding uses the subset that the reference encoder can represent. Its CLI
rejects `~` in field names and cannot represent `|` within a picture
description. Either character fails the preview with a specific message, and
OAC does not strip it. [Xiph](https://xiph.org/flac/documentation_tools_flac.html)
documents the relevant CLI.

Picture bytes go through the shared image inspection, which also accepts
imported BMP, GIF and WebP. The JPEG/PNG selection restriction of the download
UI does not apply here. Metadata keeps the existing bounds: 256 tag values,
64 KiB per value and 32 MiB of total metadata read from FLAC. FLAC's own block
and image-format constraints also apply.

Plain WAV output does not embed tags or artwork. The preview lists the losses
for each affected output, including FLAC tags/artwork that the user explicitly
disabled. Conversion does not transfer WAV non-audio chunks or embedded FLAC
CUE/application blocks, and their presence produces a warning. This command
does not generate a CUE sheet. The original file stays available with all of
its metadata.

## Responsibilities and recovery

| Component | Responsibility |
| --- | --- |
| `audiofiles/source.py`, `validation.py` | Bounded decoding and complete PCM validation |
| `audiofiles/metadata.py` | Import file metadata and identify container losses |
| `application/conversion/prepare.py` | Validate inputs, preset capabilities and output paths; freeze the preview |
| `application/conversion/naming.py` | Project metadata into naming tokens without changing tags |
| `application/conversion/job.py` | Admit a whole batch and observe/cancel its queue tasks |
| `encoding/sources.py` | Validate read-only originals and decode attempt-local PCM |
| `encoding/wave.py`, `flac.py` | Produce and independently validate output audio |
| `encoding/queue.py`, `store.py`, `publication.py` | Existing durable task state and publication |
| `ui/workflows/convert_audio.py` | File selection, preview and progress |

`AudioFileInput` records the resolved original path, filesystem identity,
whole-file SHA-256 and decoded PCM digest. It is a separate type from the
queue-owned `PcmInput`. The queue never registers originals as owned temporary
sources, so discard cannot delete them. The job commits every file/preset
consumer atomically before conversion begins. A restart can therefore recover
the whole admitted batch, including files that had not begun decoding.

Each attempt revalidates the original and decodes it into its owned working
directory in bounded blocks. The decoded PCM must match the preview digest. The
adapter writes a staged output, then reads and decodes it independently to
verify the complete decoded PCM. FLAC and WAV require equality with the source
PCM. MP3 records its lossy validation separately. Both compressed adapters
check the planned metadata. Publication reuses the existing journal and its
no-overwrite move. The publisher rechecks the staged file's hash before
publication, including for resumed prepared outputs. A filename or an existing
file alone never counts as a successful result.

Cancellation waits for workers and subprocesses to stop. It removes unpublished
working audio unless a journaled publication still needs it to finish. Failed
and interrupted tasks stay in **Compression Queue** for Resume or removal. A new
attempt decodes the original again when necessary. A missing or changed
original fails safely. Cancellation and discard leave complete outputs
untouched.

`conversion.log` and `encoding.json` live in the new output directory. The
command writes nothing beside the input files. The two files record
source/output paths, task status, PCM checksums and lengths, metadata losses
and failures. They are file-processing receipts and make no drive-read,
Test/Copy, AccurateRip or CTDB claims. Queue retries refresh them from the
durable task results. Removing completed tasks from the queue keeps their batch
receipt. Retrying a remaining task updates its result and keeps the results of
completed sibling tasks.

## Offline validation

Extract tracks or an image from the virtual workspace, compress the WAVs and
decompress the resulting FLACs or MP3s. The commands use the workspace's
separate queue and the ordinary readers/adapters, with no internet connection
or physical drive. **Compare WAVs** can compare these outputs, and its
generated examples also work as conversion inputs. Future encoders must work
through these same file and virtual-workspace interfaces.

The regression suite checks exact WAV/FLAC round trips, MP3 decoded
length/metadata, repeated metadata, multiple picture roles, multiple presets,
immutable inputs, collisions, malformed audio, cancellation, and process
termination at the queue, decode and publication stages. UI tests run both menu
actions without a drive and cover shutdown during selection and preview. The
virtual round trip compares output PCM with independently addressed generated
source audio.
