# CUE import and image splitting

Use **Tools → Split WAV By CUE Sheet**, choose a mode, then select a CUE sheet and
an output folder. The original menu label is retained; WAV, FLAC, MP3, ALAC and Opus sources
are supported. The dialog previews the filenames and lengths before starting.
No disc needs to be loaded. Sources may be a single image, one file per track,
or EAC's noncompliant arrangement with a track's INDEX 00 and INDEX 01 in different
files. Higher indices can also cross file boundaries.

| Mode | Recorded audio selected |
| --- | --- |
| With Gaps | INDEX 01 through the next track's INDEX 01; the following pregap belongs to the preceding output. Audio before the first INDEX 01 is omitted. |
| With Gaps Corrected | INDEX 00, when present, otherwise INDEX 01, through the next track's corresponding start. Stored first-track pregap audio is retained. |
| Leave Out Gaps | INDEX 01 through the next track's INDEX 00, or INDEX 01 if it has no recorded pregap. |
| Individual Indices | Each stored index through the next index, including stored INDEX 00 and higher indices. Zero-length INDEX 00 does not create an empty file. |

The last interval ends at the exact source length. A partial final sector is
preserved. PREGAP and POSTGAP declarations describe silence that is absent from
the source; splitting does not synthesize it. Their timing is retained in the
rewritten CUE. This distinction is shown before splitting.

## Files, metadata and processing

FILE lines that name a missing file fall back to the same name with another
audio extension or letter case, with a notice, as described in
[CD writing](CD_WRITING.md).

Input audio must be stereo, signed 16-bit, 44.1 kHz PCM in WAV or lossless FLAC.
WAV input with leftover bytes inside its audio data chunk is rejected before
splitting. Declared RIFF and data-chunk lengths must fit the physical file, even
when only 1–3 bytes are missing beyond the last complete stereo frame. Complete
frames in a partial CD sector remain valid; RIFF padding and following metadata
chunks are not audio.
The bundled FLAC decoder is reused. Each complete source is checked before output
work, including FLAC's stored MD5 when present. File identity is checked before
and after streaming to reject changed inputs. Audio is read in bounded chunks;
the application never decodes the whole album into memory.

Unicode CUE text is detected from UTF-8 or a UTF-16 BOM. Windows-1252 is an explicit
choice for older sheets. Parsing uses exact keywords, line-specific errors,
bounded text (4 MiB, 40,000 lines, 8,192 characters per line), increasing track and
index numbers, and validated file-relative times. Up to 99 tracks with 100 indices
each may reference separate files. Every track needs INDEX 01. Data tracks,
unsupported commands and unresolved audio paths fail before output starts. Windows path separators in relative references are accepted;
an unavailable absolute Windows path is not guessed on another operating system.
A `CDTEXTFILE` the sheet names is read for titles and artists; when it holds
several languages, a **CD-Text language** choice picks one. Fields present in
the CUE are used as well.

Embedded FLAC tags take precedence by default; CUE metadata fills absent fields.
Select **Use CUE metadata instead** in the preview to apply deliberate CUE edits.
This reverses precedence only for fields supplied by the CUE; other embedded tags
remain intact. The choice is frozen in the job plan and recorded in its receipt.
CUE indices and audio boundaries are used in either case.

Metadata sources are normalized separately before precedence is applied.
`YEAR` maps to `DATE`, `TOTALDISCS` to `DISCTOTAL`, and `DISCNUMBER=2/3` becomes
separate disc-number and disc-total fields. When a source supplies both alias
spellings, its preferred `DATE` or `DISCTOTAL` values take precedence. This retains
a full date when a separate year is also present. Conflicting nonempty separate
and combined disc totals within the same source are rejected.

The parser records field presence, including `TITLE ""`, `PERFORMER ""` and
`SONGWRITER ""` at album and track scope. With CUE metadata preferred, these clear
the corresponding field instead of falling back to embedded values or album
defaults. Export preserves empty declarations, so reopening a generated sheet
does not undo them. Display strings are projections of the parsed native tags;
they do not determine whether a field was supplied.

One metadata resolver applies this policy before naming, encoding and CUE export.
Native tags retain separate values, their order and identical duplicates. Display
strings never replace those values. Semicolons are literal text, not separators;
the application does not guess whether a joined CUE performer was edited.
Standard CUE `PERFORMER` fields hold a single display value. A generated sheet
beside FLAC therefore leaves embedded artist lists intact when reimported with
the default policy. No private artist-list syntax is added.

Album and track title, performer, composer, date, genre, comments, disc numbering,
catalog number, ISRC and supported track flags survive where their destination
format permits them. WAV output does not embed tags or cover artwork. Before
splitting, the preview lists fields that the WAV/CUE output cannot fully retain,
including repeated artists, unsupported fields and text changed by CUE quoting
or length limits. Without CUE output, all supplied metadata is absent from WAV.
The check uses the actual rendered sheet and importer rather than a second
format-support list. FLAC retains the full resolved native values.
The CUE output model carries composers only as ordered `COMPOSER` tags. Export
writes one `REM COMPOSER` per value and retains album defaults and track overrides
at their existing scopes. `SONGWRITER` becomes a native composer tag during parsing.
Display text is never used to synthesize a track override; semicolons within a
composer's name are not treated as separators.
Shared album fields become CUE defaults; differing values retain their
track scope. One-track FLAC sources retain their own identifiers. An image's track
identifiers are not copied to every slice, and the
first file's recording identifiers are not inherited by later files. Existing
front-cover artwork feeds the ordinary encoder metadata preparation.

Only valid thirteen-digit catalog numbers and compact ISRCs use the structured
`CATALOG` and `ISRC` commands. Other identifiers, including twelve-digit barcodes
and hyphenated ISRCs, remain intact in `REM BARCODE` / `REM ISRC` metadata, which
OpenAudioCopy reimports. Other applications may ignore these comment fields.
The generated sheet must satisfy the same line and byte limits as the parser;
oversized inherited text fails preparation before output files are created. Native
encoder tags are unchanged, and splitting without a CUE does not impose CUE's limits.

Native folder and filename templates and enabled output presets are reused.
The first preset writes beside the WAV files in the split's folder; an
additional preset writes there too, or in its own folder template below the
chosen destination, and a folder's first preset alone has a CUE sheet there, as
in an extraction ([Output folders](AUDIO_OUTPUT.md#output-folders)). Two
output sets that would write one path are refused before any file is read.
The default processing preserves the selected PCM exactly. Explicitly enabled
normalization and silence trimming use the existing shared processing stage;
the preview displays active processing, and source and output digests remain
separate. Creating a CUE sheet disables silence trimming, with a visible explanation,
so exported indices continue to refer to
the audio. A non-sector-aligned index introduced by unusual source geometry cannot
be represented in CUE and is rejected when CUE output is requested; audio can
still be split without a new CUE.

The job creates a new output folder and does not overwrite source files or an
existing output folder. WAV publication and every encoder use the existing output
validation. CUE sheets are published only after all their referenced audio files
are complete. Cancellation keeps previously published files, removes unfinished
staging audio, and waits for owned encoder work to stop. Failed encoder tasks
retain checked PCM for the ordinary compression queue's retry workflow.

`split.json` records the input CUE hash, metadata preference, resolved metadata,
resolved source paths and PCM digests, selected intervals, processing, presets and
output checks. The [JSON format](JSON_FORMATS.md#cue-splitting) references output
filenames instead of repeating their mappings. `split.log` is a file-processing
receipt. Neither presents the operation as a fresh drive read or claims
AccurateRip/CTDB verification. Read-offset correction and secure rereading do not
apply to saved files.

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

The file job does not construct a fake optical drive or extraction plan. The
encoder batch no longer needs a disc extraction plan: it receives output geometry,
per-file tags, presets and the destination. New codecs therefore use the same
queue and metadata interface for disc extraction and file splitting.

## Offline exercise and validation

In the virtual workspace, choose the short Clean disc and create a WAV or FLAC
image with its CUE. Split the saved sheet through Tools using each mode. The full
album and CD Extra audio image use the same route; no new simulation algorithm or
internet access is involved. Corrected and individual-index modes preserve the
stored first pregap. With Gaps deliberately omits it according to the rule above.
To try metadata precedence, export a tagged FLAC image, edit its CUE album title
or genre, then reopen the splitter. Toggle **Use CUE metadata instead** to preview
the change. WAV/CUE metadata limitations appear before starting the job.

Tests compare exact PCM against independent source intervals for all four modes,
single-file and multi-file layouts, WAV and FLAC, noncompliant CUEs, partial tails,
higher indices, synthetic gaps and metadata. Integration covers offline virtual
image round trips, processing, cancellation, changed/truncated sources, corrupt
FLAC MD5, multiple-preset retry, and actual window shutdown during validation and
rendering.

Two independent verifiers completed. Their confirmed findings—album composer loss,
a parser limit that rejected larger index splits, and recording-identifier leakage
between source files—were fixed and regression-tested.

The full macOS suite passed 2,826 tests. The 318 focused Linux checks also passed,
covering splitting, offline demo round trips, encoding, output and saved-file
playback. Ruff lint/format and Pyrefly passed. Native Windows runtime validation
remains unverified; this milestone does not require optical hardware.

The metadata and declared-WAV-length follow-up passed 448 focused macOS checks
and 169 Linux checks, including generated-sheet reimport, oversized inherited
comments rejected before output creation, absent partial-frame bytes, saved-file
playback and offline virtual image splitting. Ruff and Pyrefly also passed.

The metadata-precedence follow-up passed 321 focused checks on each of macOS and
Linux. Coverage includes two successive real FLAC splits in every mode, repeated
artists and album artists, duplicates, literal semicolons, explicit CUE overrides,
composer scopes, WAV loss warnings, the preview control and offline virtual-image
naming and encoding. PCM is compared with independent expected source intervals.
Ruff lint/format and Pyrefly passed.

The alias and explicit-empty follow-up passed 342 focused checks on each of macOS
and Linux. It covers precedence across equivalent date/disc fields, combined disc
numbers, empty album and track overrides, filename fallbacks, and two successive
WAV/CUE or FLAC/CUE splits in all four modes. Existing repeated-artist/composer,
PCM, UI and virtual-disc checks remain included. Ruff and Pyrefly passed.
