# Audio images and CUE export

For the inverse operation on saved files, see
[CUE import and image splitting](../tools/CUE_SPLITTING.md).

**Copy Image & Create CUE Sheet → Uncompressed** extracts all audio tracks into
WAV images with CUE sheets. Each contiguous audio region in a session gets its own
pair. Data tracks and intersession space are never read as audio. Known pregaps,
including accessible first-track hidden audio, stay in the image. OpenAudioCopy
plans a CUE sheet only after every gap is known and index discovery is complete.

**Copy Selected Tracks → Uncompressed** retains the selected gap policy and adds
an optional **Create CUE sheets with these WAV files** checkbox. The five
**Create CUE Sheet** commands use the loaded disc layout and metadata. If gaps or
indices are unknown, a cancellable discovery dialog runs first. Complete results
lead directly to **Save CUE Sheet**; cancellation, failure or unresolved boundaries
stop the operation. An already known layout goes straight to Save As. Audio files
need not exist yet. Each audio region/session has its own sheet and save prompt.
Saving under a different CUE filename retains the planned audio filenames inside it.
Shutdown stops subsequent save prompts even when an earlier sheet has just
committed. Track, image and CUE names share the [naming plan](../metadata/METADATA.md#naming).

A **Create CUE Sheet** command describes the files an extraction writes. It
offers one sheet per output folder (see [Output folders](#output-folders)),
naming the files of that folder's first enabled preset (`.flac`, `.mp3`, …), and
proposes it in that folder when the folder exists. Kept WAV files have no sheet
of their own. Without an enabled preset, the sheet names the WAV files. Each
sheet is byte for byte the one the extraction writes beside those files
(`application/cue_export.py: standalone_cue_sheets`).

A sheet's name is the album title with the
[Character Replacements](../metadata/METADATA.md#naming) (EAC's by default) and `.cue`, as
EAC names it; an album without a title gives `Unknown Title.cue`. The
**Track CUE filename** template (`naming/cue`, default `%albumtitle%`) can name it
otherwise. An image's sheet keeps the image's name.

## Output folders

OpenAudioCopy places an extraction's files as EAC 1.8 does
(`core/planning/output_paths.py`):

- The **album folder** is the chosen output folder plus the album folder
  template (`naming/folder`, or the various-artists folder). Without a
  template the files go straight into the chosen folder. A range always does.
- The **first enabled preset** writes its files in the album folder, beside
  the WAV files, with the same names and its own extension. It has no folder of
  its own.
- **Keep WAV files beside the encoded files** (`encoding/keep_wave`, EAC's
  *Delete WAV after compression* switched off) leaves the WAV files there.
  Kept WAV files belong to the first preset's log, CUE sheet and playlist; they
  have none of their own. Without any preset the WAV files are the output.
- Each **additional preset** writes in the album folder too, or in its own
  **folder template** (Compression Options → Output Presets → *Write to its own
  folder*), relative to the chosen output folder, as EAC's secondary encoder
  uses its *Additional Filename* scheme. An empty template is the chosen folder
  itself. The template has the album folder's tokens and rules, and its
  replace-spaces setting. It has no various-artists variant. A preset without
  its own template follows the album folder, including the various-artists
  folder; a preset with one uses it for every album. Track names always come
  from the main naming scheme.
- **One log, CUE sheet and playlist per folder.** The first preset of a folder
  writes that folder's CUE sheet and playlist, naming its own files. Each
  preset's report goes into the folder's log, `<artist> - <album>.log` (or the
  image's or range's name): the first report, then each further preset's,
  appended after EAC's separator with its own checksum
  ([Extraction logs](../extraction/EXTRACTION_LOGS.md#one-report-per-output-set)).
- The **manifest** stays in the album folder and records every output set, its
  folder and every log.
- **Planning refuses collisions before reading.** When two output sets would
  write one audio file, CUE sheet or playlist, compared without case, planning
  stops, names both and suggests a folder template for the later preset. For a
  WAV preset first with kept WAV files, it suggests not keeping them. Examples
  are two presets with one extension in one folder, or a WAV preset with kept
  WAV files. Planning also refuses existing files, as before.

For example, with the album folder `%albumartist%/%albumtitle%`, FLAC first,
an MP3 preset without a folder, an Opus preset in
`Portable/%albumartist%/%albumtitle%`, and kept WAV files:

```text
Artist/Album/01 - Title.wav
Artist/Album/01 - Title.flac
Artist/Album/01 - Title.mp3
Artist/Album/Album.cue                 FILE lines name the .flac files
Artist/Album/Album.m3u8                the .flac files
Artist/Album/Artist - Album.log        FLAC report, separator, MP3 report
Artist/Album/Artist - Album.json       manifest: every output set and log
Portable/Artist/Album/01 - Title.opus
Portable/Artist/Album/Album.cue        FILE lines name the .opus files
Portable/Artist/Album/Album.m3u8
Portable/Artist/Album/Artist - Album.log
```

### EAC 1.8's placement

EAC 1.8 builds every path from one base directory: the directory set in
Directories (*Use this directory*), or the folder it asks for with *Ask every
time*. The main naming scheme in Filename options, in which a backslash creates
folders, gives each track's name, with its various-artists variant and *Replace
spaces by underscores*. The WAV file is base + name + `.wav`; the primary
encoder's file is base + the same name + its extension, beside the WAV. There is
no per-encoder folder. *Delete WAV after compression*, on by default, removes the
WAV once the encoded file exists and the encoder succeeded or its return code is
not checked. The secondary encoder has no folder setting; its *Additional
Filename* scheme starts as a copy of the main one under the same base directory.
EAC does not detect that both schemes name the same file, and the secondary
encoder overwrites it. EAC writes M3U playlists beside the files of each
scheme. It writes the main log in the deepest folder common to the main
scheme's paths as `<CD artist> - <CD title>.log`, with EAC's filename
replacements (`_-_` with replace spaces); the secondary encoder's log goes in
its scheme's folder. When a log of the same path exists, EAC appends the new
report after CRLF, 60 hyphens, CRLF, CRLF. The kept WAV has no log of its own.

Where EAC overwrites and loses data, OpenAudioCopy refuses colliding paths
before reading. It also allows any number of additional presets, each with its
own folder template.

### Earlier layout

Before this layout, each preset wrote into `<album folder>/<preset identifier>/`
with its own CUE sheet, playlist and log there (ranges used
`<name> - <preset identifier>` names), and kept WAV files had their own sheet,
playlist and album log. Those folders stay as they are, and nothing reads their
layout back. Saved-file features (Verify Saved Rips, tagging, conversion,
splitting) work on the files they are given. The library keeps checksums but no
paths, and a new rip of the same album appends to the folder's log and manifest
as before. Repair after extraction works from the extraction's own record.
Saved extractions and queued encoder or repair work written by an earlier
version have another record format. OpenAudioCopy lists them as unreadable or
sets them aside, lets the user remove them, and does not resume them
([Resumable extraction](../extraction/RESUMABLE_EXTRACTION.md)). Saved output
presets load without a folder template and write in the album folder.

## Ownership

`core/models/output.py` contains immutable file, source-span and CUE records.
`core/planning/output.py` groups selected audio into files;
`core/planning/cue.py` maps discovered disc indices to file positions. Both
extraction and standalone export consume this same plan. Unrepresentable times,
contradictory index chronology and partially represented pregaps fail preflight.

The extraction stream applies reading strategy, sample correction,
missing-sample policy and AccurateRip checksum accumulation per track. A rip that
writes a CUE sheet or an image always fills missing offset samples with silence.
A CUE index is a position in its file, and leaving samples out of a file's
beginning would move every later index by the read offset
(`ExtractionPlan.effective_missing_samples`). The log's **Fill up missing offset
samples with silence** line then reports Yes, and a warning says why. Track files
without a sheet keep the selected setting and can be shorter. Image
output routes those streams into one bounded-memory disk spool. `outputs/pcm.py`
accumulates the whole-file digest; per-track digests retain their exact output
coverage. Track verification boundaries do not move with CUE index positions
or gap ownership.

`core/jobs/runner.py` writes and rereads each WAV before publication. An image and
its CUE are staged together; a publication error or cancellation rolls back that
pair. Earlier completed pairs survive. Track-file CUEs publish only after their
audio has completed. Publication refuses overwrites, and unfinished spools are
removed. The rollback covers one operation and does not survive a power loss.

`application/cue_export.py` saves one planned sheet without inspecting audio files.
It stages a complete file before publication; Save As confirms replacement of an
existing sheet. Cancelled or failed staging preserves the existing file. Separate
session sheets are independent saves, so cancelling a later prompt keeps earlier
sheets. Extraction and encoding still validate their audio before publication.
`outputs/cue.py` only serializes planned records. Qt dialogs
freeze plans before work, run I/O in workers and wait for cancellation cleanup.
Results and the manifest list whole-file hashes, CUE paths and each track's sample
range within its output file.

## Gap arrangements

| Arrangement | Audio files | CUE treatment |
| --- | --- | --- |
| Image | All known audio in each region, including pregaps | One FILE; indices are relative to its first stored sector |
| Gaps appended to previous | Each track begins at INDEX 01 and includes the following gap | EAC noncompliant cross-file INDEX 00/01 ordering |
| Gaps appended to next | Each track starts at its own INDEX 00 | INDEX 00/01 stay inside that track's file |
| Gaps left out | Track bodies only | PREGAP represents omitted duration as silence |

Appending to the previous track omits the first selected track's pregap when no
preceding selected file contains it. Like EAC, the sheet uses PREGAP. An explicit
warning states that this directive cannot restore original hidden audio.
Selecting images or appending gaps to the next track preserves known pregap audio.
Discontinuous selections produce separate sheets, with their source track numbers.

## EAC noncompliant behavior

The noncompliant arrangement follows EAC 1.8's noncompliant sheets: declare the
next TRACK, its metadata and INDEX 00 while the preceding FILE remains active;
switch FILE before INDEX 01 without repeating the TRACK declaration. Gapless
tracks start with their own FILE. Higher indices, first-track PREGAP, PRE/DCP
flags, quote replacement, repeated spaces, CRLF and the 80-byte metadata limit
are covered by fixed synthetic fixtures.
See [fixture coverage](../../tests/fixtures/cue/README.md).
The sheets leave out EAC's incomplete mixed-data declarations. They describe
exported audio only and do not replicate a multisession or data disc.

## CUE sheet format

`outputs/cue.py` writes every sheet in the layout of the four kinds of CUE sheet
EAC 1.8 creates. Below, each kind is called a writer:

- Single WAV file, also used by image extraction;
- Gaps left out;
- Gaps corrected (appended to next track);
- Noncompliant (appended to previous track).

EAC writes no sheet during track extraction; OpenAudioCopy writes one when
**Create CUE sheet after extraction** is on, in the same layout.

### Header

In this order:

1. `REM GENRE <genre>`, the album's first genre, when it has one.
2. `REM DATE <year>`, the year of the album's date, when it is above zero.
3. `REM DISCID XXXXXXXX`, always, with the CDDB disc ID in eight uppercase
   hexadecimal digits. An album's `CDDB_DISCID` tag is used when it holds one; otherwise the
   ID is computed from the full TOC (`core/identifiers.py: cddb_id`).
4. `REM COMMENT`, always. It names the writer: `"OpenAudioCopy <version>"`, or
   `"ExactAudioCopy v1.8"` when **EAC log compatibility mode** is on. The
   manifest names OpenAudioCopy either way. An album comment stays in the audio
   files' tags; EAC writes no other comment.
5. `CATALOG <mcn>`, unquoted, when the disc's catalog number was read.
6. With **Use CD-Text information in CUE sheet generation** on: `PERFORMER`,
   `TITLE` and `REM COMPOSER`, always, `""` when empty.

A REM value is quoted only when it contains a space, as EAC quotes it;
an empty value is written `""`. OpenAudioCopy's own lines follow EAC's header:
`REM WARNING` for each measured limitation of the sheet, then `REM DISCNUMBER`,
`REM TOTALDISCS`, and `REM BARCODE` or `REM ISRC` for identifiers that are not
valid CATALOG or ISRC values. OpenAudioCopy no longer writes `REM CREATED_BY`
or `REM SOURCE_SESSION`; a sheet for a selection or a later session says so in a
warning.

### Tracks

Per track, in this order: `TITLE`, `PERFORMER` and `REM COMPOSER` (with CD-Text
on, always, `""` when empty), `ISRC <code>` unquoted when read, other REM
fields, `FLAGS` with the tokens in the order PRE DCP 4CH, `PREGAP`, then the
indices. No current source sets the 4CH flag; the order is ready for it. The
writer cuts TITLE, PERFORMER and REM COMPOSER longer than 80 bytes to 77 bytes
plus `...`, in the album header as in the tracks, and replaces `"` with `'`.

A track without its own performer gets the album's PERFORMER. EAC writes `""`
there, and a CUE reader lets that empty track PERFORMER override the album's.
The same applies to REM COMPOSER when the album has a composer.

Index placement by writer, with S = INDEX 01, E = the end of the track before
(where the following gap begins) and G0 = the sectors before the first track:

| Writer | Index placement |
| --- | --- |
| Noncompliant | `INDEX 01 00:00:00` in the track's own file; a following gap's `TRACK`, its metadata and `INDEX 00` at E − S are declared before the next `FILE` |
| Gaps left out | `PREGAP` of the gap, then `INDEX 01 00:00:00` |
| Corrected | `INDEX 00 00:00:00`, then `INDEX 01` at the gap's length |
| Single file | One `FILE`; `INDEX 01` at S, `INDEX 00` at E, and `INDEX 00 00:00:00` on the first track when the file starts before it |

Higher indices are relative to the file's start. Times are `mm:ss:ff`.

**The first PREGAP** counts from sector 0, as in EAC: a
first track at sector 300 gets `PREGAP 00:04:00`. A first pregap that
hidden-audio discovery extended before sector 0 does not lengthen it. The sheet
leaves that part implicit, like the two seconds before sector 0 that every disc
has, and a warning names the sectors. Images and files with gaps appended to the next
track keep that audio, and their indices count from the file's first sector.

### Bytes

- CRLF line ends for every writer.
- **CUE sheet text encoding** (EAC Options → Tools, `tools/cue_encoding`):
  - UTF-8 without a byte order mark, the default;
  - UTF-8 with a byte order mark;
  - ANSI, as EAC writes it: the system's Windows ANSI code page on Windows,
    Windows-1252 elsewhere. Windows conversion uses `WideCharToMultiByte` with
    the ANSI code page (0), no flags and `.` for a character the code page
    lacks, which gives the text EAC's sheets show. Elsewhere the character is
    replaced with `.`.
    When anything was replaced, a `REM WARNING` says so, and a second one when
    a FILE name changed, since that name no longer matches its file.
- The 80-byte limit counts the bytes of the selected encoding.

### Deliberate differences from EAC

- **FILE names the files OpenAudioCopy writes**, including `.flac` and `.mp3`
  with the `MP3` keyword for MP3. EAC always writes `<name>.wav` and `WAVE`.
  An encoded file keeps the conventional `WAVE` keyword.
- UTF-8 is the default encoding; ANSI is a choice.
- `REM WARNING`, `REM DISCNUMBER`, `REM TOTALDISCS` and the REM forms of invalid
  identifiers are OpenAudioCopy's.
- The first PREGAP never includes the part of a pregap before sector 0, which
  EAC cannot discover.
- A track performer or composer falls back to the album's; EAC writes `""`.
- A track with several composers gets one `REM COMPOSER` line for each, which
  OpenAudioCopy's reader keeps as separate values; EAC has one composer field.
- A REM value is quoted when a space occurs anywhere in it; EAC quotes it only
  when the space falls within the first 256 bytes.
- Outside Windows, OpenAudioCopy has no best-fit mapping. A character Windows
  would map to a similar one (for example `ā` to `a`) becomes `.`.
- A sheet's name follows the **Track CUE filename** template; EAC uses the
  album title and offers a Save dialog.

### Not established

- EAC's handling of data tracks after the first track, mixed-mode sheets and
  sheets for later sessions has not been compared; OpenAudioCopy writes
  audio-only sheets with a warning.
- Whether EAC's single-file writer pads or leaves out missing offset samples.
- How EAC names the file of each track, and how it handles a very long line.
- The conversion of a surrogate pair: one or two default characters.
- Windows conversion has not been run; the ANSI tests run on Linux with
  Windows-1252.

`tests/demo/fixtures/cue_sheets` holds one frozen reference sheet per writer for
the short virtual test disc; `tests/demo/test_cue_sheets.py` reads every sheet
back with an independent parser and checks each index against the audio written
at it and the disc's authored layout.

## Validation and limits

Deterministic tests compare exact image PCM with independent expected bytes and
equivalent track extraction across offsets, block sizes, reading modes, negative
first pregaps, higher indices and session boundaries. A separate small parser
checks emitted file-relative CUE positions. Other tests exercise cancellation,
corrupted output rereads, collisions, rollback, reports and all real UI commands.
Two independent verifier reviews added regression coverage for these paths.

On 27 October 2026, all 1,226 tests passed on macOS and in the Linux arm64
container with offscreen Qt. Ruff, formatting, native and Windows-target Pyrefly
checks passed. Clean installation of the built wheels exercised track and image
extraction, CUE publication, cached AccurateRip verification and Qt loading.
The run did not include Windows runtime or physical-drive validation.

Output supports CD-format WAV and the [encoding pipeline](ENCODING.md) for
FLAC, ALAC, MP3, Opus and command-line encoders.
[Saved extractions](../extraction/RESUMABLE_EXTRACTION.md) finish interrupted
encoding after a restart, and [Audio CD writing](../writing/CD_WRITING.md)
covers burning. Full data-disc imaging remains separate work.
