# Standalone audio-file conversion

**Tools → Compress WAVs** accepts WAV, FLAC, MP3, ALAC/M4A and Opus files. Choose an output
folder and one or all enabled presets, review the input/output list, then press
**Convert**. **Tools → Decompress** accepts FLAC, MP3, ALAC and Opus and writes WAV. A disc need not be
loaded. The source format is currently stereo 44.1 kHz, 16-bit PCM, matching the
rest of the file-processing core. Unsupported formats fail before work is queued.

The default name preserves the input basename, subject to the existing portable
filename rules. Optional naming uses OAC Options' folder/track templates and each
file's metadata. Missing track numbers remain unknown; selecting files does not
assign new track numbers. Conversion does not apply extraction normalization,
silence trimming, drive offsets or gap policies.

Each operation creates a new `Converted audio-<id>` directory. Preset identifiers
separate output folders. Existing files are never overwritten. Codec settings and
user-selected encoder executables are the same typed presets used by extraction.
WAV uses the native writer through the same validation and publication lifecycle.
MP3 uses typed LAME presets; see [MP3 integration](MP3.md) for input limits,
ID3 metadata and the separate lossy validation result.

## Metadata

FLAC output retains ordered repeated tag values and every supported embedded
picture, including its role and description. Display strings and filename
templates do not replace native tags. Native tag names are printable text;
codec adapters validate destination-specific syntax. The FLAC reader accepts
comment names according to [RFC 9639 §8.6](https://www.rfc-editor.org/rfc/rfc9639.html#section-8.6),
including spaces and punctuation, with case-insensitive names. Re-encoding uses
the reference encoder's representable subset: its CLI rejects `~` in field names
and cannot represent `|` within a picture description. These fail the preview
with a specific message; they are not silently stripped. The relevant CLI is
documented by [Xiph](https://xiph.org/flac/documentation_tools_flac.html).

Picture bytes go through shared image inspection, including imported BMP, GIF
and WebP, not the download UI's JPEG/PNG selection restriction. Metadata retains
the existing bounds: 256 tag values, 64 KiB per value and 32 MiB total metadata
read from FLAC. FLAC's individual block and image-format constraints also apply.

Plain WAV output does not embed tags or artwork. The preview lists losses for
each affected output, including explicitly disabled FLAC tags/artwork. WAV
non-audio chunks and embedded FLAC CUE/application blocks are not transferred;
their presence produces a warning. This command does not generate a CUE sheet.
The original file remains available with all of its metadata.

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
whole-file SHA-256 and decoded PCM digest. It is distinct from queue-owned
`PcmInput`. Originals are never registered as owned temporary sources and
discard cannot delete them. Every file/preset consumer is committed atomically
before conversion begins. Restart can therefore recover the whole admitted batch,
including files that had not begun decoding.

Each attempt revalidates the original and decodes it into its owned working
directory using bounded blocks. The decoded PCM must match the preview digest.
The adapter writes a staged output and independently reads/decodes it to verify
the complete decoded PCM. FLAC/WAV require source PCM equality; MP3 records
lossy validation separately. Both compressed adapters check planned metadata. Publication
reuses the existing journal and its no-overwrite move. The staged file's hash
is rechecked before publication, including resumed prepared outputs.
No successful result is inferred solely from a filename or an existing file.

Cancellation waits for workers and subprocesses to stop. Unpublished working
audio is removed unless needed to finish a journaled publication. Failed and
interrupted tasks remain in **Compression Queue** for Resume or removal. A new
attempt decodes the original again when necessary; a missing or changed original
fails safely. Complete outputs remain untouched on cancellation or discard.

`conversion.log` and `encoding.json` live in the new output directory, never
beside the input files. They record source/output paths, task status, PCM checksums and lengths,
metadata losses and failures. These are file-processing receipts, with no drive
read, Test/Copy, AccurateRip or CTDB claims. Queue retries refresh them from the
durable task results.
Removing completed tasks from the queue does not erase their batch receipt;
retrying a remaining task updates its result while preserving completed siblings.

## Offline validation

Extract tracks or an image from the virtual workspace, compress the WAVs and
decompress the resulting FLACs or MP3s. The commands use the workspace's separate queue
and the ordinary readers/adapters; no internet or physical drive is involved.
**Compare WAVs** can compare these outputs, and its generated examples are also
suitable conversion inputs. Future encoders must work through these same file
and virtual-workspace interfaces.

The regression suite checks exact WAV/FLAC round trips and MP3 decoded length/metadata, repeated metadata,
multiple picture roles, multiple presets, immutable inputs, collisions, malformed
audio, cancellation, and process termination at queue/decode/publication stages.
UI tests exercise both menu actions without a drive and shutdown during selection
and preview. The virtual round trip compares output PCM with independently
addressed generated source audio.
