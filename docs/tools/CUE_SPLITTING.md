# CUE import and image splitting

Use **Tools → Split WAV By CUE Sheet**, choose a mode, then select a CUE sheet
and an output folder. The menu keeps its original label and accepts WAV, FLAC,
MP3, ALAC and Opus sources. The dialog previews the filenames and lengths
before it starts. The command works without a loaded disc. Sources may be a
single image, one file per track, or EAC's noncompliant arrangement with a
track's INDEX 00 and INDEX 01 in different files. Higher indices can also cross
file boundaries.

| Mode | Recorded audio selected |
| --- | --- |
| With Gaps | INDEX 01 through the next track's INDEX 01. The following pregap belongs to the preceding output. Audio before the first INDEX 01 is omitted. |
| With Gaps Corrected | INDEX 00, when present, otherwise INDEX 01, through the next track's corresponding start. Stored first-track pregap audio is kept. |
| Leave Out Gaps | INDEX 01 through the next track's INDEX 00, or INDEX 01 if it has no recorded pregap. |
| Individual Indices | Each stored index through the next index, including stored INDEX 00 and higher indices. A zero-length INDEX 00 does not create an empty file. |

The last interval ends at the exact source length, and a partial final sector
stays in the output. PREGAP and POSTGAP declarations describe silence that the
source does not contain. Splitting does not synthesize that silence. The
rewritten CUE keeps their timing, and the preview shows this distinction before
splitting.

## Files, metadata and processing

When a FILE line names a missing file, the splitter falls back to the same name
with another audio extension or letter case and shows a notice, as described in
[CD writing](../writing/CD_WRITING.md).

The splitter reads WAV, FLAC, MP3, ALAC (`.m4a`) and Opus sources through
`FileSource`. WAV and FLAC input must hold stereo, signed 16-bit, 44.1 kHz PCM.
The splitter rejects WAV input with leftover bytes inside its audio data
chunk before splitting. Declared RIFF and data-chunk lengths must fit the
physical file, even when only 1 to 3 bytes are missing beyond the last complete
stereo frame. Complete frames in a partial CD sector remain valid. RIFF padding
and any metadata chunks that follow it are not audio. The splitter reuses the
bundled FLAC decoder. It checks each complete source before output work,
including FLAC's stored MD5 when present. It checks file identity before and
after streaming and rejects changed inputs. It reads audio in bounded chunks and
never decodes the whole album into memory.

The parser detects Unicode CUE text from UTF-8 or a UTF-16 BOM. Windows-1252 is
an explicit choice for older sheets. Parsing uses exact keywords, line-specific
errors, bounded text (4 MiB, 40,000 lines, 8,192 characters per line),
increasing track and index numbers, and validated file-relative times. Up to 99
tracks with 100 indices each may reference separate files. Every track needs
INDEX 01. Data tracks, unsupported commands and unresolved audio paths fail
before output starts. The parser accepts Windows path separators in relative
references. It does not guess an unavailable absolute Windows path on another
operating system. When the sheet names a `CDTEXTFILE`, the splitter reads
titles and artists from it. If that file holds several languages, a
**CD-Text language** choice picks one. The splitter also uses the fields present
in the CUE.

By default, embedded FLAC tags take precedence and CUE metadata fills absent
fields. Select **Use CUE metadata instead** in the preview to apply deliberate
CUE edits. This reverses precedence only for fields that the CUE supplies, and
other embedded tags stay intact. The job plan freezes the choice and its receipt
records it. CUE indices and audio boundaries apply in either case.

The resolver normalizes each metadata source separately before it applies
precedence. `YEAR` maps to `DATE`, `TOTALDISCS` to `DISCTOTAL`, and
`DISCNUMBER=2/3` becomes separate disc-number and disc-total fields. When a
source supplies both alias spellings, its preferred `DATE` or `DISCTOTAL` values
take precedence. This keeps a full date when a separate year is also present.
The resolver rejects conflicting nonempty separate and combined disc totals
within the same source.

The parser records field presence, including `TITLE ""`, `PERFORMER ""` and
`SONGWRITER ""` at album and track scope. With CUE metadata preferred, these
clear the corresponding field. Embedded values and album defaults do not fill
it. Export keeps empty declarations, so reopening a generated sheet does not
undo them. Display strings are projections of the parsed native tags and do not
decide whether a field was supplied.

One metadata resolver applies this policy before naming, encoding and CUE
export. Native tags keep separate values, their order and identical duplicates.
Display strings never replace those values. Semicolons are literal text. The
application does not guess whether the user edited a joined CUE performer.
Standard CUE `PERFORMER` fields hold a single display value. When the user
reimports a generated sheet beside FLAC with the default policy, the embedded
artist lists therefore stay intact. The export adds no private artist-list
syntax.

Album and track title, performer, composer, date, genre, comments, disc
numbering, catalog number, ISRC and supported track flags survive where their
destination format permits them. WAV output does not embed tags or cover
artwork. Before splitting, the preview lists fields that the WAV/CUE output
cannot fully keep, including repeated artists, unsupported fields and text that
CUE quoting or length limits change. Without CUE output, WAV carries none of the
supplied metadata. The check renders the actual sheet and runs the importer on
it, so there is no second format-support list. FLAC keeps the full resolved
native values. The CUE output model carries composers only as ordered
`COMPOSER` tags. Export writes one `REM COMPOSER` per value and keeps album
defaults and track overrides at their existing scopes. The parser turns
`SONGWRITER` into a native composer tag. Export never builds a track override
from display text, and semicolons within a composer's name are not separators.
Shared album fields become CUE defaults, and differing values keep their track
scope. One-track FLAC sources keep their own identifiers. The splitter does not
copy an image's track identifiers to every slice, and later files do not
inherit the first file's recording identifiers. Existing front-cover artwork
goes into the ordinary encoder metadata preparation.

Only valid thirteen-digit catalog numbers and compact ISRCs use the structured
`CATALOG` and `ISRC` commands. Other identifiers, including twelve-digit
barcodes and hyphenated ISRCs, stay intact in `REM BARCODE` / `REM ISRC`
metadata, which OpenAudioCopy reimports. Other applications may ignore these
comment fields. The generated sheet must satisfy the same line and byte limits
as the parser. Oversized inherited text fails preparation before any output
file exists. Native encoder tags are unchanged, and splitting without a CUE
does not impose CUE's limits.

Splitting reuses the native folder and filename templates and the enabled
output presets. The first preset writes beside the WAV files in the split's
folder. An additional preset writes there too, or in its own folder template
below the chosen destination. Only the first preset in a folder gets a CUE sheet
there, as in an extraction
([Output folders](../output/AUDIO_OUTPUT.md#output-folders)). The splitter
refuses two output sets that would write one path before it reads any file.
The default processing keeps the selected PCM exactly. Explicitly enabled
normalization and silence trimming use the existing shared processing stage.
The preview shows the active processing, and the source and output digests stay
separate. Creating a CUE sheet disables silence trimming and shows why, so the
exported indices still point at the right audio. CUE cannot represent an index
that unusual source geometry leaves off a sector boundary. The splitter rejects
such an index when CUE output is requested. The audio can still be split
without a new CUE.

The job creates a new output folder. It does not overwrite source files or an
existing output folder. WAV publication and every encoder use the existing
output validation. The job publishes CUE sheets only after all the audio files
they reference are complete. Cancellation keeps previously published files,
removes unfinished staging audio, and waits for owned encoder work to stop.
Failed encoder tasks keep their checked PCM for the ordinary compression
queue's retry workflow.

`split.json` records the input CUE hash, metadata preference, resolved
metadata, resolved source paths and PCM digests, selected intervals,
processing, presets and output checks. The
[JSON format](../architecture/JSON_FORMATS.md#cue-splitting) refers to output
filenames and does not repeat their mappings. `split.log` is a file-processing
receipt. Neither file presents the operation as a fresh drive read or claims
AccurateRip/CTDB verification. Read-offset correction and secure rereading do
not apply to saved files.

## Architecture

| Module | Responsibility |
| --- | --- |
| `core/cue/model.py`, `parser.py`, `constraints.py` | Immutable input records, shared syntax/size limits and bounded text parsing |
| `core/cue/planning.py` | Mode-specific intervals and file-local source slices |
| `core/cue/export.py` | Mapping retained indices into rewritten CUE files |
| `audiofiles/source.py`, `wave.py` | Shared WAV/FLAC source and declared RIFF extent validation used by splitting and saved-file playback |
| `application/splitting/prepare.py`, `metadata.py`, `fields.py` | Path resolution, source-field normalization, metadata scope and precedence, names and immutable job plan |
| `application/splitting/render.py`, `job.py` | Input validation, shared PCM processing and output writing |
| `application/splitting/report.py` | File-job receipt and structured results |
| `encoding/plan.py` | File-oriented encoder input shared by extraction, repair and splitting |
| `encoding/planning.py` | Projection of a disc extraction plan into encoder inputs |
| `ui/workflows/split_audio.py` | File selection, preview, worker lifetime and progress |

The file job builds no simulated optical drive and no extraction plan. The
encoder batch does not need a disc extraction plan. It receives the output
geometry, per-file tags, presets and the destination. New codecs therefore use
the same queue and metadata interface for disc extraction and file splitting.

## Offline exercise and validation

In the virtual workspace, choose the short Clean disc and create a WAV or FLAC
image with its CUE. Split the saved sheet through Tools in each mode. The full
album and the CD Extra audio image take the same route, with the ordinary
splitting code and no internet access. The corrected and individual-index modes
keep the stored first pregap. With Gaps omits it, following the rule above. To
try metadata precedence, export a tagged FLAC image, edit its CUE album title
or genre, then reopen the splitter. Toggle **Use CUE metadata instead** to
preview the change. WAV/CUE metadata limitations appear before the job starts.

Tests compare exact PCM against independent source intervals for all four
modes, single-file and multi-file layouts, WAV and FLAC, noncompliant CUEs,
partial tails, higher indices, synthetic gaps and metadata. Integration covers
offline virtual image round trips, processing, cancellation, changed/truncated
sources, corrupt FLAC MD5, multiple-preset retry, and actual window shutdown
during validation and rendering.

Two independent verifiers reviewed this feature. They confirmed three findings,
which were fixed and covered by regression tests: album composer loss, a parser
limit that rejected larger index splits, and recording identifiers leaking
between source files.

The full macOS suite passed 2,826 tests. The 318 focused Linux checks also
passed, covering splitting, offline demo round trips, encoding, output and
saved-file playback. Ruff lint/format and Pyrefly passed. Native Windows runtime
validation remains unverified. This milestone does not require optical
hardware.

The metadata and declared-WAV-length follow-up passed 448 focused macOS checks
and 169 Linux checks. They include generated-sheet reimport, rejection of
oversized inherited comments before output creation, absent partial-frame
bytes, saved-file playback and offline virtual image splitting. Ruff and
Pyrefly also passed.

The metadata-precedence follow-up passed 321 focused checks on each of macOS
and Linux. Coverage includes two successive real FLAC splits in every mode,
repeated artists and album artists, duplicates, literal semicolons, explicit
CUE overrides, composer scopes, WAV loss warnings, the preview control and
offline virtual-image naming and encoding. The tests compare PCM with
independent expected source intervals. Ruff lint/format and Pyrefly passed.

The alias and explicit-empty follow-up passed 342 focused checks on each of
macOS and Linux. It covers precedence across equivalent date/disc fields,
combined disc numbers, empty album and track overrides, filename fallbacks, and
two successive WAV/CUE or FLAC/CUE splits in all four modes. The existing
repeated-artist/composer, PCM, UI and virtual-disc checks are still included.
Ruff and Pyrefly passed.
