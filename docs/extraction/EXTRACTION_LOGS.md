# Extraction logs

OpenAudioCopy writes its extraction logs in EAC 1.8's format: the same
sections, labels, alignment, blank lines and result conventions. Two modes
differ only where EAC names itself:

- **Normal logs** begin `OpenAudioCopy <version>` and `OpenAudioCopy extraction
  logfile from …`. Everything OpenAudioCopy reports that EAC's log has no line
  for goes into a separate `---- OpenAudioCopy` section after `End of status
  report`, framed as EAC frames external report sections.
- **EAC log compatibility mode**, in OAC Options → Tools and off by default,
  begins `Exact Audio Copy V1.8 from 15. July 2024` and `EAC extraction logfile
  from …`, names the CTDB section as the plugin does and leaves the
  OpenAudioCopy section out.

The machine-readable manifest records every fact in both modes, and always
names OpenAudioCopy and its real version as the writer. Compatibility mode
does not claim that EAC performed the extraction or that any log checker
accepts the log.

The specification below describes EAC 1.8's log format, with labels as EAC
writes them in English. Two captured logs, from EAC V1.0 beta 3 and V1.3 in
`tests/outputs/fixtures/log_checksum/`, confirm the header, TOC and track-block
forms. `tests/outputs/test_eac_log_bytes.py` compares the header and TOC with
the first of them byte for byte.

## File

- UTF-16LE with the BOM `FF FE`, CRLF line ends.
- A report added to an existing log is preceded by CRLF, 60 hyphens, CRLF and
  CRLF, as EAC appends.
- The checksum line `==== Log checksum <64 hex digits> ====` follows a blank
  line and covers everything before it, including external sections. See [EAC
  checksums](../verification/EAC_CHECKSUMS.md).
- OpenAudioCopy leaves an existing log under the same name unchanged when it
  is not UTF-16 with a BOM. EAC would append to it regardless. OpenAudioCopy
  writes a numbered log beside it, such as `Artist - Album (1).log`, and
  publication still succeeds. It notes this in the OpenAudioCopy section and
  lists the file under `unappendable_logs` in the manifest.

## Header

Every label line is `leftjust(label, W) + " : " + value`, where W is the
length of the longest label of its block.

1. Title, blank line. EAC: `Exact Audio Copy` and its version.
2. Heading, blank line:
   `<writer> extraction logfile from {day}. {Month} {year}, {hour}:{MM}`. Day
   and hour have no leading zero; the minute always has two digits. Month names
   are EAC's own, always English, independent of the process locale. The time is
   the run's frozen completion time in local time, so that saving later cannot
   change a signed report.
3. `{artist} / {album}`, blank line. An empty value is written as `-`.
4. `Used drive  : {drive name}`, blank line.
5. Read mode, blank line:
   - Burst, Fast and Paranoid: `Read mode : Burst`, `Fast` or `Paranoid`
     alone, width 9.
   - Secure: `Read mode`, `Utilize accurate stream`, `Defeat audio cache`,
     `Make use of C2 pointers`, width 23.
6. Settings, blank line: `Read offset correction`, `Overread into Lead-In and
   Lead-Out`, `Fill up missing offset samples with silence`, `Delete leading and
   trailing silent blocks`, `Null samples used in CRC calculations : Yes`,
   `Normalize to : N %` only when normalizing, `Used interface` and, in the
   track report only, `Gap handling` with one of `Not detected, thus appended to
   previous track` (when gaps were not detected), `Appended to previous track`,
   `Appended to next track` or `Left out`. Width 43.
7. Output, then two blank lines:
   - Test only: `Performing a test extraction only`, no output block.
   - WAV, or a WAV output preset: `Used output format : Internal WAV Routines`
     and `Sample format : 44.100 Hz; 16 Bit; Stereo`, width 18.
   - Any other preset, run by an external command-line encoder:
     `Used output format : User Defined Encoder`, `Add ID3 tag`,
     `Command line compressor` and `Additional command line options` only when
     the encoder has options. Width 31 even when the options line is left out.
8. `TOC of the extracted CD`, blank line, the table, two blank lines.

### TOC table

- Column header `"     Track |   Start  |  Length  | Start sector | End
  sector "` with one trailing space; then four spaces and 57 hyphens.
- Each row is `"    " + c(TN,7) + "|" + c(T(start),10) + "|" + c(T(len),10) +
  "|" + c(rjust(start,6),13) + " |" + c(rjust(end,6),11) + " "`, ending in three
  spaces. `c()` centres and puts the odd space on the left; TN is the track
  number padded to two characters; `T()` is `m:ss.ff` with a leading space for
  a single-digit minute. Data tracks are listed like audio tracks.

## Track reports

Track and catalog extractions use this form. A blank line separates the
blocks.

1. `Track NN` (two characters), blank line.
2. `     Filename <path>`, blank line. One line, naming the file that holds
   the track's INDEX 01 in the output set this log describes.
3. Only when gaps were detected: `     Pre-gap length` followed by a sign
   character (a space, or `-`) and `h:mm:ss.ff`, blank line. The last field
   is hundredths, or CD frames with the General **Display times using
   frames** choice. The first track always gets the line and counts the two
   seconds before the program area, as EAC does, so a track starting at
   sector 0 shows `0:00:02.00`. Other tracks get the line only when their
   pre-gap is not zero.
4. Position runs, then one blank line after the group.
   Problems are reported per second, with one line per run of consecutive
   affected seconds, `h:mm:ss` or `h:mm:ss - h:mm:ss`, labelled
   `     Timing problem ` or `     Suspicious position ` by the run's first
   second. Each run makes the item `Copy finished`. Except in Burst mode, it
   also sets the error flag.
5. If nothing was delivered: `     Copy aborted`, and the block ends.
6. `     Missing samples`, which is not written with silence deletion, and
   `     Too many samples` both make the item `Copy finished` and set the
   error flag.
   `     File write error` sets only the error flag, so a file that alone
   could not be written keeps `Copy OK`.
7. `     Peak level N.N %`, `     Extraction speed N.N X`,
   `     Track quality N.N %` (Secure and Paranoid only).
8. `     Test CRC XXXXXXXX` and `     Copy CRC XXXXXXXX` for the
   passes that ran; a zero CRC is omitted.
9. One AccurateRip line when AccurateRip is active; see
   [AccurateRip reporting](../verification/ACCURATERIP_LOGS.md).
10. `     Copy OK` or `     Copy finished`.

Test-only runs end each block the same way. EAC has no "Test OK".

After the blocks: a blank line; when AccurateRip is active, a blank line, the
AccurateRip summary and a blank line; `No errors occurred` or `There
were errors`; a blank line; `End of status report`.

## Range reports

Ranges and disc images use this form.

1. `Range status and errors`, blank line.
2. `Selected range`; for a selected range followed by `   (Sectors
   a-b)` on the same line; blank line.
3. Filename line, blank line; position runs.
4. If nothing was delivered: `     Copy aborted`, blank line, `End of status
   report`. No summaries.
5. Length and write errors, Peak level, Extraction speed, `     Range quality`,
   Test and Copy CRC, `Copy OK` or `Copy finished`.
6. Blank line, the error summary.
7. When AccurateRip is active: a blank line, a line holding one space,
   `AccurateRip summary`, a line holding one space, one line per track
   of the range, a line holding one space, then the summary.
8. Blank line, `End of status report`.

## Index reports

Index-based files use this form. Each block is `Track NN, Index NN`, a blank
line, position runs, then `Copy aborted`, or the length and write errors, Peak
level, Extraction speed, Track quality and the status. An index block has no
Filename, Pre-gap, CRC or AccurateRip line. After the last block: a blank line;
when AccurateRip is active, `AccurateRip summary`, a blank line, the per-track
lines, a blank line, the summary and a blank line; then the error summary, a
blank line and `End of status report`.

## The error summary

EAC writes `No errors occurred` only when no item set the error flag and no
item was stopped. Position runs set the flag, except in Burst mode. Missing or
too many samples and file write errors set it too. OpenAudioCopy also sets it
for a read that failed and for a run that failed. A cancelled run, a skipped
track or an aborted item counts as stopped. A Test/Copy CRC mismatch and an
AccurateRip mismatch do not set the flag. The OpenAudioCopy section and the
manifest report the mismatch. The place where Test and Copy differ does not set
it either, because it is not a suspicious position.

## What OpenAudioCopy reports in its own section

After the CTDB section, normal logs end with:

```
---- OpenAudioCopy

<settings EAC has no field for: output preset, tags, cover, compressor version,
catalog excerpt settings>
<processing notes>

Track  N
     <facts about that item>

AccurateRip
<counts EAC's five categories leave out>

<run notes: failure, cancellation, file write errors, warnings, retained audio,
unappendable logs, de-emphasis and lossy output>
```

Item facts include incomplete passes, audio replaced with silence, samples left
out of the file, and Test/Copy comparisons other than a match, such as `Test
and copy results do not match` or `Test and copy: Not comparable`. They include
where Test and Copy differ, as in `Test and Copy differ at 0:04:11 (sectors
306860–306879)`. Such a line gives the second in the item's file and the disc
sectors of each run of differing 20-sector blocks. In an item of several
tracks, the track comes first. Item facts also include source and output CRCs
of processed files, silence-trimming counts, peaks measured from incomplete
coverage, the CRCs of finished passes of an aborted item, outputs that were not
published, data-boundary facts such as `Sectors a - b` and `Pre-gap of
following data track NN not measured`, every AccurateRip record and calculated
checksum of a mismatch, zero-confidence and unavailable lookups, matches at
another pressing's offset and CUETools DB results of other passes.

The run notes state each fact once. A warning whose fact an item's lines
already state is left out of the log: a Test & Copy comparison, written in its
track's lines, and an unmeasured data pregap, written with the sectors read.
A fact that both a CUE sheet and the run report, such as an assumed gap, is
worded alike by both and listed once. A CUE sheet's warnings are the run's
only when the run wrote that sheet. The manifest keeps every warning. The
section name uses exactly four hyphens, because log checkers treat five as the
end of a report.

## One report per output set

EAC writes a separate report for its secondary encoder, in the folder of its
files, and appends it to the main log when both have one path. OpenAudioCopy
writes one report per output set and one log per folder, as described in
[Output folders](../output/AUDIO_OUTPUT.md#output-folders):

- the album log, `<album folder>/<name>.log`, starts with the first preset's
  report, or the WAV files' report when no preset is used. Kept WAV files belong
  to the first preset's report and have no log of their own;
- each additional preset's report is appended to the log of its folder: the
  album log when it writes there, or `<its folder>/<name>.log`, whose first
  report it is otherwise. Ranges and images use the same rule under their own
  name, `<name>.log`.

Each appended report follows EAC's separator of CRLF, 60 hyphens, CRLF, CRLF,
and ends with its own log checksum, as EAC's appended logs do. Each report's
Filename and output lines name its own files and encoder, and the rest describes
the same rip. With private report paths, a file is named relative to the album
folder, or by its name alone when it lies outside it. The manifest lists every
report under `logs`, in the order of its log, with the log's path and the output
set it describes (`wav` or the preset identifier). A repair outcome is appended
once to every log file.

## Errors inside an item

As in EAC, an error in one track is reported in its block and the extraction
goes on with the next:

- A read whose block has fewer or more bytes than requested records **Missing
  samples** or **Too many samples** on the pass. The block shows the line and
  `Copy finished`. OpenAudioCopy never publishes the incomplete file, and the
  OpenAudioCopy section says so.
- A command that returns audio labelled with another position is a **Timing
  problem** at the addressed sectors, followed by `Copy aborted`. When the
  secure reader finds audio out of step with the audio before it, because the
  drive read a block from another position, that audio is marked as a timing
  problem at its seconds. Every other unresolved frame is a suspicious
  position. When both fall in one second of audio, that second is reported as
  a timing problem.
- A file that cannot be written or validated is a **File write error** in its
  item, in the log of its output set. Nothing is published for that file, and
  the other files are published. An encoder failure is also a job failure, so
  that encoding can be retried.
- With **Fill up missing offset samples with silence** off, samples that offset
  correction needs but cannot read are left out and the file is that much
  shorter. Its expected length is the full length minus those samples, so the
  item is `Copy OK`, as in EAC. The manifest lists the omitted ranges in
  `omitted_ranges`. A rip that writes a CUE sheet or an image fills them with
  silence regardless, so that every index stays exact. Its settings line then
  reads `Yes`, as the manifest's settings do, and a `Warning:` line says why.

Read errors other than these, media changes and cancellation still end the
run.

## Log name

The log is named `<artist> - <album>.log` in the album folder, with EAC's
default replacements in each part:
`"`→`''`, `\`→`-`, `/`→`,`, `:`→`-`, `*`→`x`, `?` removed,
`<`→`[`, `>`→`]`, `|`→`!`. With **Replace spaces by underscores** the spaces
become underscores, as in `Artist_-_Album.log`. Empty values become `Unknown
Artist` and `Unknown Title`. An image or a range log takes its audio file's
name. Save Log proposes the same name.

## Measurements and CRCs

- Peak level uses the retained source before fades and normalization,
  truncated to one decimal by `peak × 1000 / 32767`.
- Test/Copy CRCs describe retained source PCM. With silence deletion, they cover
  the retained interval. Source and output CRCs of processed files are in the
  OpenAudioCopy section.
- Extraction speed divides the file's duration by its measured acquisition and
  processing time. An unmeasured time gives no speed line.
- Track quality is the reads the mode plans divided by the reads it made,
  `floor(1000 × planned / made)` tenths of a percent. Only extra work lowers
  it: rereads, repeated commands whose audio could not be lined up, and
  reading a block one sector at a time. Reads that only set the reading up,
  such as taking a start position or clearing the drive's cache, are not
  counted, so a clean read is 100.0 %, as in EAC's logs. OpenAudioCopy counts
  sectors, so a one-sector read weighs less than a whole block's read. The
  value can differ slightly from EAC's for the same damage, because the two
  readers do different extra work.

## Not established

- `Selected bitrate` and `Quality` lines: EAC fills them from its own encoder
  settings. OpenAudioCopy has no such values and leaves both lines out.
- `Adapter: N  ID: M` after the drive name: a Windows SCSI address that the
  drive record does not hold. It is left out.
- `Used interface`: EAC writes `Native Win32 interface for Win NT & 2000` or
  `Installed external ASPI interface`. OpenAudioCopy writes what it used:
  `OpenAudioCopy hardware adapter` or `Virtual audio disc`.
- `Use compression offset` and `Combined read/write offset correction` are not
  written. OpenAudioCopy has neither setting.
- When EAC adds `   (Sectors a-b)` to `Selected range`. OpenAudioCopy adds it
  to selected ranges and leaves it off images.
- Every condition under which EAC writes `Timing problem` in place of
  `Suspicious position`.
- Whether the CTDB plugin's text ends with an extra blank line before the
  checksum. The V1.0 capture, written by plugin V2.1.3, has one. The CUETools
  2.2.6 plugin sources do not produce it, so OpenAudioCopy writes none.
- EAC's handling of a stopped item whose file was being written.
  OpenAudioCopy reports such an item as `Copy aborted`.
- Missing samples and timing problems from block sizes and addresses can
  only arise with a drive interface that reports them. The hardware adapter
  treats a short transfer as a failed, retried read and labels every block with
  its address. The virtual workspace uses that adapter, so it produces timing
  problems only through out-of-step audio. The lower-level virtual drive's
  faults cover missing and too many samples.

## Validation

`tests/demo/fixtures/eac_logs/` holds one frozen reference log per report
form, normal and compatible, each built from a virtual-disc rip
(`tests/demo/test_eac_log_references.py`). `tests/demo/test_eac_log_scenarios.py`
covers write errors, suspicious positions, timing problems, AccurateRip
mismatch, absence, zero confidence and unavailability, a partial CTDB
selection, Burst mode, and reports appended per folder in the virtual workspace
(`tests/demo/test_output_layout.py`).
`tests/outputs/fixtures/eac_log_reference/` holds hand-authored body
expectations. None of these tests compares the logs with EAC's on a physical
drive.
