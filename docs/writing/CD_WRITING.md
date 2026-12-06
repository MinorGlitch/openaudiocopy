# Audio CD writing

Use **Tools → Write CD-R** (Alt+W). This opens the independent **CD Layout Editor**.
Add WAV, FLAC, MP3, ALAC or Opus files, or open a CUE sheet. Reorder tracks and
edit their titles, performers, composers, ISRC, pregaps, additional indices,
pre-emphasis and digital-copy flags. A `.oacdisc` project preserves the exact
source slices and settings. Reopening checks that its input files have not changed.

The layout editor has a recorder selector, graphical layout, track/index table
and Used Files list. Selecting an index in the graph selects its table row.

- **Graphical CD Layout.** A time ruler runs under the graph. The zoom buttons
  magnify it, with a scroll bar while zoomed. **Play**, **Pause** and **Stop**
  play the layout as it will be written. Generated gaps play as silence, and
  playback decodes files with the writer's own plan. Playback starts at the
  selected row, or where the graph was clicked. A cursor and the Track / Index
  / Time readouts follow it. Editing the layout stops playback of the old layout.
- **Selection.** Ctrl and Shift select several rows in the list; Ctrl+click
  does the same in the graph. **Remove** deletes every selected track and index,
  and **Move up** / **Move down** move the selected tracks together.
- **Index Edit.** **Layout → Edit Selected Indices...** edits every selected
  row at once, as EAC's Index Edit does. Track and Index show which rows are
  edited. For one row, an index inside recorded audio moves by its **Relative
  time** (its position in the track's audio) or **Absolute time**; each follows
  the other as it is typed. An INDEX 00 of generated silence shows **Gap
  length** instead, and the rows after it move with it. The start of a track's
  audio does not move, and several rows show `--:--.--`. **Track ISRC** needs
  every row in one track. **Copy protected** and **Pre-emphasis** are
  three-state for tracks that differ; the third state leaves each track as it
  was. Copy protected is the inverse of the list's DCP (digital copy
  permitted) flag. OK refuses with EAC's messages, such as "Time position
  intersects with previous index !" for an index moved to or before the row
  above. Index Edit does not renumber indices. **Track Properties...** (the
  **Track properties…** button, or double-click) keeps OAC's editor for one track's
  titles, performers, composers, gaps and indices.
- **Moving tracks.** Drag a track in the graph to another position. As in EAC,
  only one track ("stream") moves at a time. With several selected, dragging
  says "It is only possible to move one stream!". Dragging selected rows in the
  list moves all their tracks.
- **Columns.** The list shows each row's Start and its **Relative Position**,
  counted from the track's INDEX 01 (pregap positions are negative). Used Files
  numbers each file under **Filenr**.
- **Confirmations, with EAC's wording.** **New** and **Load CUE / project** ask
  before replacing a layout. Closing asks only when the layout has edits that
  were not saved to a CUE sheet or project. Adding a file that is already in the
  layout asks first. The editor lists files it cannot read together under "The
  following files were not accepted as audio source" and adds the rest.
- **Menus.** File, Layout and CD-R follow EAC's commands, wording, order and
  separators, with access keys. OAC keeps its shortcuts, **Save Project...**,
  **Move Track Up / Down** and **Full Erase CD-RW...**. OAC remembers **Add 2
  Second Gap On Append** between sessions.
- **Display CD-R Information...** shows EAC's fields: used, free and total space,
  content type (the disc type the drive reports, such as "CD-DA or CD-ROM"), CD
  status (Empty, Open Session or Finished), CD manufacturer and write strategy.
  OAC adds the media identifier (the name this kind of disc was saved under), the
  ATIP lead-in (the time code that identifies the manufacturer), disc kind,
  whether it is erasable and the recorder. A field the recorder does not report
  shows "Unknown". OAC names the manufacturer from the ATIP lead-in with
  libburn's table, on every platform that reports the lead-in.
- **Test CD-R Capacity...** simulates writing 95 minutes of silence to a blank
  disc with the laser off, as EAC does, and lets the write run past the disc's
  nominal size. As in EAC, the overburn capacity is where the recorder stopped
  accepting it, less one minute of margin. The result shows nominal
  and overburn capacity in minutes, sectors and MB (2048-byte sectors, as
  printed on discs), the manufacturer and the ATIP lead-in. Nothing is
  recorded, and Cancel stops it at once. libburn runs the test on Linux and
  OAC's raw writer on macOS and Windows, where it needs a recorder that reports
  raw writing and test writing. When the recorder refuses to simulate
  past the nominal size, the result says the overburn capacity could not be
  measured.
- **Saved CD-R types.** As in EAC, the user can save a result at or above the
  nominal capacity under a **Media identifier** of up to 32 characters, such as
  "Verbatim 80". The field offers names already saved for discs of the same
  nominal capacity. A later test of the same kind of disc shows its saved name
  and keeps the saved overburn capacity beside the new measurement, where EAC
  replaces it. Types saved by OAC match on the ATIP lead-in and
  nominal capacity. **CD-R → Import EAC CD-R Types...** reads EAC's
  `CDRTYPES.DAT` without changing it; those types have no lead-in and match on
  the manufacturer's name and nominal capacity, so a type whose manufacturer
  EAC names differently from OAC does not match automatically. OAC stores saved
  types in `cdr-types.json` beside the drive offsets. When the next type is
  saved, OAC keeps an unreadable file as `cdr-types.unreadable.json`.
- **Writer page per drive.** Drive Options → Writer's "Drive is able to write
  UPC/ISRC" and "Drive is able to write CD-Text" boxes say what the drive can
  write, as in EAC. **Detect Write Features...** shows what the recorder
  reports, and its **Apply** ticks the boxes from it, as EAC's does; **OK**
  closes it without changing them. The write options start from that drive's
  boxes when its disc is checked. **Create Offset Test CD**, beside the write
  offset, writes EAC's offset test CD with that offset, as EAC does
  ([CD copying and calibration](COPYING_AND_CALIBRATION.md#calibration)).
- **Options...** opens OAC Options → Write, which holds the layout editor's
  CD-Text and default copy-flag options, as EAC's button does.
- **CD-Text size.** The write options and the writing service both refuse,
  before writing, CD-Text that does not fit in a disc's 253 text packs (about
  3 kB), with EAC's "Too much CD-Text information!" message.

**Layout** commands append tracks, append stored INDEX 00 + 01 audio or append
files as new indices in the last track. INDEX 00 + 01 uses the file's opening
audio as the pregap. With **Add 2 Second Gap on Append**, the editor inserts
silence between newly appended ordinary tracks. Track and index editors use minutes,
seconds and CD frames. Removing an index marker does not remove its audio.

**File → Edit CUE Sheet** opens a separate text editor. Applying it validates and
loads the edited CUE through the ordinary importer; invalid text leaves the
current layout intact. **Save CUE Sheet** writes UTF-8 with a BOM and replaces
the destination atomically. Relative FILE paths use the CUE's location. Whole
files, shared-image track slices, stored pregaps, additional indices, generated
gaps, metadata and PRE/DCP flags can round-trip. Layouts with arbitrary source
trims, repeated sources, internal generated silence, physical-prefix audio or
required format conversion use **Save Project**, because ordinary CUE cannot
represent those layouts exactly. The editor checks source identities before and
after CUE serialization.

**CD information** is a separate dialog with EAC's **CD title**, **Various
artists**, **CD artist** and **CD UPC**, plus OAC's **CD composer**. As in EAC,
Various artists stands for the CD artist "Various Artists". The box is ticked
for an artist that starts with "various". Ticking it puts "Various Artists" in
place of the typed artist, and unticking brings the typed artist back. OAC
writes that artist to the disc's CD-Text and the CUE. OK refuses a UPC that is
not empty or 13 characters with EAC's "UPC must contain 13 characters !"; OAC
also takes a 12-digit UPC-A and writes it with its leading zero. **Write CD**
opens write options before starting any preparation or recording. Writing then
has its own progress dialog. After the recorder settles, progress closes and a
completion message reports success, cancellation or failure. **Show Details**
contains the full result and report location. The layout window keeps editable
authoring controls apart from running recorder controls. Native menus follow
the active document on macOS.
If writing succeeds but requested read-back mismatches, fails or is cancelled,
the completion message warns that the disc was written but verification did not
succeed. It does not label that result as a fully successful job.

For CUE sheets, choose **CUE text → Windows-1252** when the file uses that
encoding. **Unicode (automatic)** accepts UTF-8 and BOM-marked UTF-16.
An unsuccessful open leaves the current project intact.

A CUE sheet's FILE lines name files relative to the CUE's own folder. Shared
rips often change after EAC wrote their CUE: the WAV files are compressed,
renamed with fuller titles ("02 - Thats It.wav" becoming "02 - That's It
(feat. …).flac"), or named on Windows in other letter case. OAC looks for the
file of each FILE line in this order:

1. the file as named;
2. the same name in any letter case with an audio extension OAC reads (FLAC,
   WAV, ALAC, MP3, Opus), as foobar2000 and CUETools do;
3. when the CUE has one FILE line per track, as EAC's multiple-file CUE sheets
   do, the one audio file in that folder whose name starts with the same track
   number.

Every line must resolve, and no file may serve two lines. Otherwise OAC refuses
the CUE and names the file the CUE gave, or the files that could each be meant.
One line in the window says how many files stood in; in **Used Files** each
of them is shown in italics, with the name the CUE gives it in its tooltip.
OAC still checks each CUE index against the length of the file found. The same
rule applies to the CD Layout Editor, Split WAV By CUE Sheet and TAO gap
removal.

Imported 12-digit UPC barcodes gain a leading zero for the 13-digit MCN field;
standard hyphenated ISRCs become compact uppercase codes. Other values remain
editable in the project. Writing with **Write MCN / ISRC** enabled requires valid
disc codes before audio preparation or recorder access. Turning it off omits
those codes from the disc while retaining them in the project and source files.

The project prepares one checked 44.1 kHz, 16-bit stereo PCM image before taking
the recorder. Non-CD PCM goes through the conversion component, and the project
notices show the conversion. Complete-file decoding retains codec validation.
Preparation pads track endings to whole CD sectors and reports this in the
window. OAC writes a track shorter than four seconds only after EAC's question,
"At least one track is shorter than 4 seconds, which is illegal for audio CDs!
Do you want to ignore this limitation?", and then writes it as it is, without
extending it. libburn pads such a track with silence to four seconds, so on
Linux writing reports that the recorder cannot write it and does not ask. On
Windows and macOS OAC asks the recorder to write it as it is.
Writing never modifies the files or their embedded metadata.

## Layout

The model separates recorded pregap audio, generated silence and the mandatory
silent physical prefix at sectors −150 through −1. A CUE `PREGAP` is generated
silence on every track. On the first track it follows that prefix and does not
include it. `PREGAP 00:00:32` places INDEX 01 at sector 32. EAC and OAC's own
extraction CUE sheets describe a disc whose first track starts after sector
zero this way. A sheet OAC produced therefore burns to the track starts it was
ripped from, and **Save CUE Sheet** writes the same form. The model keeps
recorded INDEX 00 audio separately.

OAC writes stereo audio CD-R and CD-RW, in one session or several (see
Sessions). It rejects data tracks, mixed-mode authoring, four-channel audio and
CUE SCMS flags before writing. It also rejects non-silent audio before sector
zero on a recorder that cannot write it.

OAC writes a project longer than the disc's nominal capacity past it only
after EAC's question. When Test CD-R Capacity saved a type for the disc, the
project may fill it up to the saved overburn capacity without a question, and
past that OAC asks "This '…' CD-R has a tested maximum capacity of … ! You
want to write more than the tested maximum limit! Do you really want to
continue?". On an untested disc it asks "You want to write more data on this
untested CD-R than allowed. This could result in a incomplete CD! Do you
really want to continue?". On Linux libburn writes past the capacity; on
macOS and Windows OAC's raw writer does (see below), on a recorder that reports
raw writing. OAC always closes a CD written past its capacity and refuses Leave
CD open, since no room is left for another session. The CD Layout Editor and
Copy CD both ask these questions.

**CD Write Options** shows EAC's fields in its order, "Free space on CD :",
"Space needed for current job :", "First track number to be written :",
"Write speed :", "Write mode :" (No Test Write or Only Test Write) and "Close
mode :" (Close CD or Leave CD open), followed by OAC's own read-back, CD-Text
and MCN/ISRC options. As in EAC, it has no offset fields. The recorder's write
offset and, for read-back, its read offset and Overread come from Drive Options
when the disc is checked, so a burn cannot use values that differ from the
drive's settings. Copy CD adds EAC's image options
([CD copying](COPYING_AND_CALIBRATION.md)).

## Sessions

**Close mode → Leave CD open** writes the session's lead-in with the pointer
to a next session (mode-5 B0, and in the first session the disc's ATIP facts
as C0), so another session can follow. Audio CD players play the first
session only. **Close CD** writes no such pointer and closes the disc.

OAC shows a disc left open as open, with its sessions and last track. Writing
to it adds a session after the previous lead-out (6,750 sectors after the
first session, 2,250 after a later one) and the new session's 4,500-sector
lead-in; its first track has the usual two-second pregap. The first track
number continues the disc's numbering, or starts where **First track number
to be written** says, on a blank disc too. Free space and space needed count
from the end of the session's first pregap. Read-back compares the new
session's tracks only, and the disc's last session must hold exactly those
tracks.

Audio before sector zero belongs to the first session; a project with it
cannot be written to a disc left open.

### OpenAudioCopy's raw writer

A drive writing session-at-once builds the lead-in itself, and the platform
libraries limit what they ask for. libburn writes session-at-once only to a
blank disc and pads tracks under four seconds. DiscRecording has no first
track number and appends only data sessions. OAC therefore renders the whole
session itself, including lead-in, subcode, CD-Text and lead-out, and writes it
in the drive's raw mode (2,352 bytes of audio with 96 bytes of raw P-W
subchannel per sector), where the drive adds nothing. The same renderer feeds
IMAPI2's raw writer on Windows.

On Linux and macOS, OAC uses the raw writer when a session needs it: for a
later session, tracks under four seconds, audio before sector zero, or, on
macOS, a first track number other than 1. Other sessions use libburn or
DiscRecording as before. Each platform's own writer stays the default, and the
raw writer takes what that writer cannot do:

- **macOS:** a project past the disc's capacity, a test write and Test CD-R
  Capacity. DiscRecording's test flag does not promise to keep the laser off.
- **Windows:** a test write, a project past the disc's capacity and Test CD-R
  Capacity, none of which IMAPI2 offers. The raw writer sends its commands
  through IMAPI's own command channel while IMAPI holds the recorder for OAC,
  so ownership and the tray stay under IMAPI's control.
- **Linux:** libburn already does all three.

A drive must report raw writing in its CD Mastering feature; a later session
also needs its raw multi-session bit. Where a drive lacks them, the dialog
offers only what the platform library can write and says why.

| | Leave CD open | Later session | First track number | Short tracks |
| --- | --- | --- | --- | --- |
| Linux, raw-capable drive | Yes | Yes (raw) | Yes | Yes (raw) |
| Linux, libburn only | Yes | No | Yes | No (padded) |
| Windows (IMAPI2 raw) | Yes | Yes | Yes | Not reported |
| macOS, raw-capable drive | Yes | Yes (raw) | Yes (raw) | Yes (raw) |
| macOS, DiscRecording only | Yes | No | No | Not reported |

Writing on Windows and macOS, and all raw writing on real drives, still
needs physical tests. See [the writing test checklist](TEST_CHECKLIST.md).
CD-Text currently uses one ISO-8859-1 block declared English (language code
0x09), as EAC's cdrdao TOC declares it with `LANGUAGE_MAP { 0: 9 }`; libburn on
Linux and the Windows raw image both write that code. OAC rejects characters
or text volumes that the block cannot represent; it does not transliterate or
truncate them. The user can explicitly disable CD-Text. MCN/ISRC and PRE/DCP
are independent controls.

The write offset and read offset are distinct signed sample-frame values.
The write offset changes the prepared writer image; the unshifted image remains
the reference for read-back. As in EAC, the write offset describes where the
writer puts the audio. A positive write offset, for a writer that puts audio
late, writes the audio that much earlier, and a negative one later. OAC drops
samples that the shift moves off either end of the disc and does not refuse the
burn for them. A positive write offset drops the disc's first samples, because
the recorder writes the silent prefix before sector zero itself, and a negative
one drops its last.
Preparation records how many samples fell off each end and whether they were
digital silence. The report holds that as `dropped_edge_frames` before the
recorder is used, and the result repeats it, as a warning when the dropped
samples contained audio. EAC drops them without saying so.

Audio that a project places in the physical negative prefix itself is a
different case. Only the raw writer can write it, and only on a recorder that
reports it can; any other recorder refuses the project with `This recorder
cannot preserve audio before sector zero`. Read-back
leaves out the samples a correction makes unreachable: those the write
correction dropped, and those the read correction places before sector zero or
in the lead-out. It reports them as not compared, with counts for each end, and
compares everything else, so a correct burn reports **Matched**. A sample inside
the compared range that cannot be read still makes read-back incomplete, and
read-back never counts inserted zeros as verified audio. The optional disc-edge
read uses the bounded boundary reader.

Read-back reads the disc once. Where that read differs from what was written,
read-back reads the whole sectors around each difference again, up to three
times, past the drive's cache (its cache bypass, or first a read elsewhere long
enough to push the passage out). A passage that matches on a later read counts
as good, and the result is **Matched**, with a note that the first read
differed in so many samples. One bad read, from dust or a drive still settling,
does not mean a bad disc. A passage that differs on every read leaves the burn
**Mismatched**, with how many samples still differ. The report keeps the first
read's comparison unchanged. When a burn differs over more than 750 sectors, or
where only an edge read reaches, read-back judges it on the first read.

## Components

- `core/writing` defines audio slices, disc layout, recorder capabilities and
  writing options. It does not import Qt or platform libraries.
- `application/writing` imports and saves projects, decodes and prepares audio,
  manages writing jobs and compares the resulting disc with the prepared source.
- `devices/writing` validates messages and runs the packaged native helper.
  Cancellation asks the helper to stop and waits for the device to settle.
  Only the user's cancellation is sent. A progress observer that raises is
  logged and reported as a warning beside the helper's own outcome. After a
  malformed or oversized message, the application stops trusting the helper's
  messages and reports the operation as failed. It does not send a
  cancellation. An aborted CD-R is ruined, one left to finish may be good, and
  the user can still cancel while the helper finishes.
  The helper runs in its own session, so Ctrl-C in a terminal that started
  OpenAudioCopy reaches it only as that cooperative request.
- `native/disc-writer` uses DiscRecording on macOS, IMAPI2 RawCD on Windows and
  libburn on Linux. Native callbacks and streams supply the prepared PCM; the
  audio-writing path has no Python callbacks. libburn 1.5.8 and nlohmann/json
  3.12.0 sources are pinned and their notices are packaged.
- `ui/writing` contains the authoring controls; file operations, preparation,
  discovery, writing, erasing and read-back run on workers. Progress delivery is
  bounded so preparing a long album cannot flood the Qt event queue.

Application ownership uses the hardware service locks, shared with reading,
playback, discovery and tray control. The native backend also acquires
exclusive access. OAC checks the inserted medium again after acquisition, so a
stale inspection cannot authorize writing to a replacement disc. It also checks
capacity, reported speed, required pregaps, indices and requested metadata.
Windows inspection reads MMC disc information through IMAPI without preparing a
write, and OAC checks capacity again after `PrepareMedia`. A protected tray lock
keeps the checked insertion in place before IMAPI takes exclusive ownership.
Device commands then use IMAPI's owning handle. Supported speeds and sector
modes accept the unsigned COM values documented by IMAPI. Windows CI includes a
hardware-free test of those arrays and their bounds.
OAC refuses a test write when the backend cannot guarantee simulation; it never
falls through to a real write. IMAPI2 RawCD cannot simulate at all, so
on Windows a test write needs a recorder whose CD Mastering feature reports
raw and test writing; OAC's raw writer then sets the Write Parameters page's
test-write bit itself.

On Linux OAC sets the writing speed with libburn's ordinary
`burn_drive_set_speed` (SET CD SPEED), as cdrskin does, with reading left at the
drive's maximum for the read-back that follows. A drive that refuses the
command chooses its own speed; the result carries a warning with the drive's
sense data and the burn goes on. A drive may also accept a speed and still write some discs slower,
choosing from its own table for that kind of disc. OAC measures the speed the
recorder actually wrote at, from its progress over the Writing stage, on every
platform; the report records it, and the result notes when it is clearly below
the selected speed ("The recorder wrote at about 10x; 16x was selected"). OAC
forwards libburn's own messages, including every refused SCSI command and its
sense data, as `diagnostic` events and saves them in the report as
`recorder_diagnostics`. The result of a failed write or erase names the
problems libburn reported.

**CD-R → Quick Erase CD-RW** blanks only the disc's table of contents, as
EAC's Quick Erase does; **Full Erase CD-RW** blanks the whole disc. Both ask with
EAC's "Erasing this CD-RW will delete all data on it!" first, show EAC's small
"Erasing CD-RW" window (Done, Est. Remaining, Cancel disabled), then "Erasing
successfully finished!" or "Errors occurred on erasing!". Closing a window
waits for the recorder operation to settle. No backend can abort an erase.
DiscRecording and IMAPI2 expose no such operation, and libburn does not
interrupt a blank command. The helper remains alive until erasure finishes, and
OAC reports an erase that ran to its end as erased, even when cancellation was
requested.
Only an explicit request cancels the helper: a `cancel` line from the
application, or SIGINT, SIGTERM or SIGHUP sent to the helper itself. When the
application disappears and its pipes close, the helper finishes the operation,
closes the disc and exits, because a CD-R aborted mid-write is ruined. It
ignores SIGPIPE and drops the progress events nobody reads without unwinding
recorder loops, so a vanished app cannot interrupt a burn, skip finalization,
leave the tray locked, or skip cleanup.

The **CD Write** window, titled **CD Write Simulation** for a test write,
follows EAC's layout: **Track** and **CD** bars, **Status**, a **Buffer** bar,
then **Written** (MB) and **Speed** beside **Time** and **Est. Remaining**.
Recorders report their progress as a share of the whole; that share of the
planned program area gives the track being written, its own progress and the
megabytes written. Speed is measured over the last three seconds, as a multiple
of audio playback (75 sectors a second). The buffer is the recorder's own on
Linux (libburn's reading of the drive), and IMAPI's buffer to the recorder on
Windows; macOS's DiscRecording reports none, so the bar stays empty there. The
virtual recorder's buffer stays full. The capacity test keeps the fuller
window; erasing, offset-test and calibration writes use EAC's small one with
**Done** and **Est. Remaining**.

Stopping a disc that is being recorded asks first, as EAC does. The Cancel
button, Escape and the close button of the progress window, and closing the
layout, copy or calibration window all open **Stop Writing**, whose default is
to continue. Declining also stops an application close that was waiting for the
window. OAC stops test writes, audio preparation, read-back and erasing
without the question, because stopping them cannot ruin a disc. On Linux OAC
does not send the drive a cancellation that arrives after libburn has accepted
the last sector. Only closing remains, so OAC completes the disc, reports it as
written with a warning, and cancels read-back. The Windows and macOS
helpers still pass a late cancellation to the system recorder; what it does then
is not established.

A system suspend during a disc-at-once burn ruins the disc, so a real write
keeps the system awake for exactly as long as the helper runs. The Windows
helper holds `ES_SYSTEM_REQUIRED` itself. On Linux the application takes a
logind block lock on `sleep:idle` through `systemd-inhibit`, with who
"OpenAudioCopy" and why "Writing an audio CD", and without a polkit prompt. Its
`cat` child waits on a pipe whose only other writer the helper inherits, so the
lock lasts until the helper exits, even after the application has gone. OAC
uses the command line tool and does not call logind's D-Bus `Inhibit`
directly. That call needs a D-Bus binding able to pass file descriptors, which
the device layer does not have, and the pipe ties the lock to the helper just
as the D-Bus descriptor would. On macOS `caffeinate -i -s -w <helper pid>`
holds the power assertions until the helper exits. If the lock cannot be taken (tool missing, permission
refused, no logind) or ends before the helper does, the burn goes on and the
result carries a warning that system sleep was not prevented. Simulations,
erasing and the virtual recorder take no lock; there is no disc for a suspend
to ruin. Neither lock covers every sleep. logind's default
`LidSwitchIgnoreInhibited=yes` still suspends on a closed laptop lid, and macOS
still sleeps on a closed lid, the Sleep command or a low battery.

## Results and read-back

Drive Options → Writer controls what happens after recording: eject, eject and
reload, or leave the disc loaded. The action runs after requested read-back has
finished. Simulations, cancelled jobs and failed writes do not move the tray;
failed or cancelled read-back also leaves it loaded. A mismatch remains visible
even when the selected tray action succeeds. The optional completion beep follows
the general notification setting and runs after the result returns to the window.

The native writer returns the inserted-disc generation while it still owns the
recorder. Read-back requires the freshly loaded reader to identify that same
insertion before opening an audio session. A missing completion generation or a
replacement disc leaves the write recorded as successful and read-back failed;
matching audio from a different insertion cannot verify the burn. Normal read
sessions continue checking that insertion throughout comparison.

Tray control checks that generation immediately before ejecting, under
the same drive lock used by reading and playback. It refuses a replacement disc.
Tray errors become separate warnings; they do not change the successful write
or its read-back result. Reload keeps that lock until
the tray closes. The JSON report records the completion action and its outcome.

**Detect Write Features** in Drive Options → Writer opens a recorder inspection
window. It shows CD-Text, MCN/ISRC, index, pregap, negative-prefix and test-write
availability, plus reported media and writing speeds. Values come from the
selected recorder's adapter query. Insert a CD before inspection; the window
never shows unavailable information as successful detection. A feature the
recorder gives no answer for is shown as **Not determined**. OAC may still
attempt it, and only a reported absence refuses a layout. Test writing is the
exception and needs a positive report. On Linux the answers come from the
drive's CD Mastering feature (002Eh): indices and recorded pregaps follow its
session-at-once bit, CD-Text is available when it reports R-W subchannel
recording and otherwise not determined, and a drive without that feature leaves
all three not determined. MCN/ISRC is always not determined because MMC has no
capability bit for it. OAC does not use libburn's own write-mode table, because
that table attributes session-at-once to every burner without asking. The
window describes the supported writing path and runs no destructive
compatibility test.

A finished write, simulation, cancelled write and failed write have separate
outcomes. Read-back has its own outcome: matched, mismatched, incomplete,
cancelled, failed or not requested. A verification failure never claims that an
already completed write did not happen. Temporary-audio cleanup errors remain
warnings alongside the successful result.

OAC checks report storage before burning. Later report-update failures produce
warnings and do not skip requested read-back. The prepared reference remains
available until comparison finishes, fails or is cancelled. The intermediate
written report marks read-back as pending; the final report records its outcome
and any earlier reporting warnings when storage is available again.

Read-back uses `read_samples`, the shared sample-offset/boundary logic, and
`compare_pcm`. It compares the full program area (including recorded pregaps),
track starts, lead-out, PRE and DCP flags. It does **not** claim read-back of the
physical lead-in/lead-out, CD-Text, MCN/ISRC or additional subchannel indices.
The writer receives those fields, and offline format tests cover them.
No checksum lookup or matching overlap substitutes for whole-area comparison.
When track 1 starts after sector zero, read-back first discovers its pregap
through the ordinary A/B/C retrieval path. The measured boundary configures the
hardware reading session; the authored layout never grants additional readable
sectors. An unconfirmed boundary prevents successful verification, and discovery
does not require unrelated later-track gaps or higher indices.

OAC creates a version-one JSON report before writing and updates it with the
prepared image hashes, options, recorder/media, native completion, comparison
results and warnings. An interrupted report is a historical record, and OAC
cannot resume the burn from it. OAC removes working PCM after the job; the
input files and saved projects remain. Read-back allows up to 30 seconds for
the newly written disc to become readable. It retries only transient readiness
errors, with cancellation between attempts.

## Virtual workspace and validation

The virtual workspace adds **Virtual disc…** beside the recorder selector.
Its secondary dialog contains **Add virtual album**, **Insert virtual disc** and
**Close virtual tray**. It uses the realistic or short album currently selected.
The recorder copies the actual prepared image and exposes it through the normal
read interface. Scenarios cover a blank CD-RW, read-back corruption, write failure,
insufficient capacity, a recorder that refuses the writing speed and a recorder
whose CD-Text and MCN/ISRC support is not determined. The write failure carries
recorder diagnostics into the report as a native failure does. The virtual
recorder also completes a disc whose cancellation arrives during closing and
finishes an erase once it has started. No optical device or online service is
required.
Automatic eject/reload uses the same service callback as native recording.
**Close virtual tray** reloads an ejected recording without replacing its PCM;
**Insert virtual disc** replaces it with the selected new-media scenario.
Recorded virtual PCM is private to the recorder's lifetime. Saved projects,
generated album inputs and writing reports remain in the virtual workspace.

Validation includes independent reading-side decoders for native P/Q and CD-Text,
byte-exact preparation and read-back, first-track CUE pregap cases, simulation,
erasure, stale media, cancellation, cleanup failure, project source changes and
Qt workflow coverage. The macOS helper is built and exercised offline. Windows
and Linux helpers have been cross-compiled and linked; this does not establish
native runtime or recorder compatibility. Physical writes, timing, drive firmware
behavior and cross-platform hardware validation remain unverified.

On Linux, no offline test covers these hardware-only behaviours: the drive's
answer to SET CD SPEED, the libburn states that decide when a cancellation is
too late to send, and what the drive reports in its CD Mastering feature. The
helper's `cd-text-packs` probe checks the CD-Text packs libburn would write
offline. Sleep prevention is tested with stand-ins for `systemd-inhibit` and
`caffeinate`, including a real child process that ends only when the helper
does. Nobody has yet observed whether logind or macOS then refuses a suspend
during a burn. The native lifecycle fixture tests a helper whose parent
disappears; no test runs that case with a recorder.

macOS callback tests also use Apple's `DRTrackSpeedTest` without a recorder.
They compare produced PCM for whole-sector and nonaligned buffer capacities,
including 131,072 bytes, pregap requests, final short transfers and end-of-data.
Read-back tests include fresh hardware sessions whose TOC has no pregap indices,
subchannel position corrections, unavailable Q, media replacement and cancellation.

See [backend research](BACKENDS.md) for SDK contracts, upstream
references and the EAC 1.8 behaviour consulted during design.

CD copying and per-drive writer calibration reuse this service. See
[CD copying and calibration](COPYING_AND_CALIBRATION.md) for the two-stage
workflow, retained images, correction signs and test-disc measurement.
