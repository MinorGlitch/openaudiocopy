# CD copying and writer-offset calibration

**Tools → Copy CD** reads the source through the extraction pipeline, then
writes its checked image through the ordinary CD writer. Both stages run
off the UI thread. The main window selects the source drive; the copy window
selects the recorder. They may be the same drive. Read the source first, swap
in a blank disc, refresh the recorder and choose **Write copy**.
The copy window separates reading the source from writing the copy. **Write copy**
opens **CD Write Options** for speed, metadata and read-back choices, with EAC's
image options:

- **Write mode** offers **Only Test Write**, a write with the laser off that
  leaves the disc blank and the image in place.
- **Delete image file after write** removes the working image, as **Discard
  saved audio** does, once a disc is written and, when read-back was requested,
  read-back matches it. After a mismatched, incomplete or cancelled read-back,
  OAC keeps the image and the result says so. Extraction and writing reports
  remain.
- **Ask before actually writing** asks EAC's "This function will actually
  write data to your empty CD-R/CD-RW !" question before a real write.

OAC remembers both options between sessions; they start unticked. Reading and
writing each use a progress window with cancellation. It closes after the worker
settles. Writing then reports its outcome in a completion message; source-read
results remain in the copy window.

**Read source CD** captures the current extraction settings, including read-error
handling, duration limits and cooling intervals. It uses the same read policy as
ordinary extraction. A stopped or skipped read cannot publish an incomplete copy
image or enable writing it.

A copy burns exactly what was read, and read-back only compares the burn with
that image. The copy window therefore lists the faults of the source read, and
`copy.json` saves them: suspicious positions, read errors, AccurateRip or CTDB
mismatches, gaps written as none and indices known to within one sector.
**Write copy** asks once per image before writing such a copy; the copy service
refuses to write it unless that question was answered with **Write anyway**.
The writing report (`write-*.json`) records the read problems, the copy's
notices and that the user accepted the problems, before the recorder is used.

The source image, its extraction report, a native writing project and a checked
`copy.json` record remain in the workspace's writing/copies directory. **Open
saved copy** resumes without the original disc, including after restarting the
app. Every write reloads the project and verifies the image's SHA-256. Write
failures and test writes do not delete the image. **Discard saved audio**
removes only the checked working image and its project/record; extraction and
writing reports remain.

A read that fails or is cancelled has no record that could be opened or
discarded later. OAC removes its audio and working files at once. Only its
extraction log and manifest stay, and the error names their folder.

## Preserved content and supported layouts

Copying currently supports one audio session with consecutive tracks and
indices. Gap/index discovery runs before extraction when needed; hidden-audio
discovery also checks for an earlier first-track prefix. When the first track
starts at sector zero and the drive returns no positions before it, the copy
starts at sector zero and says so. The program area is complete, and the
recorder writes the prefix as silence. When the drive reads only part of the
prefix, the copy names how many of the disc's first sectors it could not check.
Discovery passes over catalog-number and ISRC frames inside the prefix. A gap
that detection leaves open inside the program area still stops the copy; the
refusal names each open track with the reason detection gave. Track starts,
recorded pregaps, higher indices, lead-out, PRE and DCP flags remain in their
measured positions. CD-Text titles, artists and composers, MCN and ISRC use the
disc metadata reader and writer. OAC reports additional language blocks and
unsupported text fields. A failure to read metadata is shown, and the copy does
not claim to contain that metadata. OAC shows what the drive reported for CD-
Text, the catalog number and the ISRCs as disc information and saves it as
`metadata_summary`. Only fields that could not be read, damaged text and
conflicting identifiers appear among the notices. **CD Write Options** start
from the Writer preferences for CD-Text and UPC/ISRC, as in the writing window.

The extraction is an unchanged PCM image, with no normalization, de-emphasis,
trimming, fades or encoding. Read correction and secure-reading settings still
apply. Audio the secure reader delivers as suspicious is part of the image; it
is one of the read faults above, and the extraction report lists its positions.
AccurateRip/CTDB verification uses the shared providers and reports, with the
closed demo transport in the virtual workspace.

A read offset moves what the drive delivers past one end of the disc. OAC fills
samples that a drive cannot read there with silence, as EAC does by default,
and the copy goes ahead. The copy window and `copy.json` say how many samples at
which end; the extraction log records the setting and the affected track.
Reading again on the same drive gives the same result, so this is a notice and
needs no confirmation. With **Overread into Lead-In and Lead-Out** on a drive
that can read the edge, nothing is filled.

OAC rejects mixed-mode and multisession copies. Unresolved pre-emphasis and
incomplete layouts must be resolved first. OAC preserves conventional
hidden-track audio after sector zero. It keeps non-silent audio in the physical
−150 to −1 prefix explicitly, so a recorder without that ability rejects the
write. libburn, DiscRecording and IMAPI2 cannot write this prefix. On Linux and
macOS, OAC's raw writer writes it when the drive supports raw writing; see
[Audio CD writing](CD_WRITING.md). OAC never
moves an index or audio to make the disc fit a backend.

## Calibration

OAC writes and reads EAC's own offset test CD, so each program can measure a
disc the other wrote.

**The disc.** One audio track of 130,000 sectors, whose CDDB ID (`0206C501`) is
the one EAC lists as "EAC Offset CD". EAC recognises the disc by that ID; any
length from 129,975 to 130,049 sectors has it. OAC generates the audio on
demand while preparing the disc:

- The first six sectors of the track are silent, as on the disc EAC writes.
- From sector 6, one 26-sector block repeats. Its samples are 16-bit values from
  0 to 31 in both channels, from an additive random generator (55 words) seeded
  with 555, taken modulo 32. This gives the same noise as EAC's test CD.
- The block starting at sector 111,104 also carries the marker: 18 sample
  values 32, 34, … 66 starting 1,980 bytes into sector 111,109. Only that block
  has it.

**Measuring.** OAC reads forty sectors from sector 111,091 as the drive returns
them, without a read offset, and searches for the marker's first 32 bytes around
the twentieth sector, up to 11,759 samples either way, the later side first at
each distance. On an exact disc and reader the marker lies 681 samples before
that centre, so the value is 681 plus or minus the distance found. OAC then also
compares the whole forty sectors with the test audio at that offset; a read that
does not match gives no value.

OAC recognises an inserted offset test CD as soon as it loads. The main window
names it "EAC Offset CD" with one "Offset test" track, says to measure it with
Detect read sample offset correction, and starts no metadata lookup, since no
service knows the disc.

**What the value means**, as in EAC:

- On a disc written with **no write offset**, it is the combined read/write
  offset of the writer and this reader.
- On a disc written with the writer's **correct write offset**, it is the
  reader's own read offset.

**Drive Options → Writer → Create Offset Test CD**, beside **Write samples
offset**, asks first, as Calibrate Writer Offset does ("Write EAC's offset
test CD, about 29 minutes of noise, with a write offset of N samples?"), then
writes the disc on that drive, with the offset typed in the box, saved or not,
and shows EAC's small CD Write window (Done, Est. Remaining, Cancel). The disc
is filled with noise. Drive Options stays open with its edits.

**Drive Options → Offset / Speed → Detect read sample offset correction…**
finds an inserted offset test CD and measures it in the Detect Read Sample
Offset window (EAC's Analyzing window); **Configure drive offset…** offers the
same measurement as **Measure with offset test CD**. EAC's Apply puts the value
into the read offset whatever the disc, which is wrong for a disc written with
no write offset. OAC keeps a
report of every burn, so for a test CD it burned on this drive it knows the
write offset used:

- burned with **no write offset**, the window shows the value as the combined
  read/write offset and, with the drive's read offset known, this drive's
  **Write Offset** (combined − read). Apply enters the combined value, the
  write offset and the read offset it was worked out from, so the two always
  agree. The read offset comes from evidence first: calibrated, detected from
  a CD, or AccurateRip's published value, which OK saves as published. A typed
  read offset can be a deliberate correction, such as 0 on a drive whose read
  and write offsets cancel, so it is used only without evidence: one typed in
  the open Drive Options and not saved yet, else a saved one. When a typed
  value differs from the one used, the window says so. Under **Information**
  one line says what Apply sets;
- burned with a **write offset**, the value is the drive's read offset, which
  Apply enters as EAC's does.

OAC treats a test CD it did not burn, or one of several burns at different
write offsets, as EAC does.

**Tools → Calibrate Writer Offset** is OAC's guided version. It writes the test
CD with no write offset on a chosen recorder, reads it in a chosen reader, and
works out the writer correction from the combined offset and the reader's known
correction: write offset = combined offset − read offset, as in EAC. **Save
correction** stores it for that recorder. Without a known reader correction,
the window shows only the combined offset and disables saving. OAC keeps a
receipt for each burn, so **Open saved test…** can measure the disc later or on
another reader. Test discs OAC wrote before it used EAC's disc cannot be
opened; write a new one.

One module, `core/offsets.py`, holds these rules for every reader, writer,
calibration and offset window: the read offset, the write offset, the combined
offset (read + write), combined mode (read with the combined offset, burn with
none), what a burn does with the write offset, and what an offset test CD
measures given how it was burned.

**Write samples offset** has EAC's meaning. It says where the writer puts the
audio, so the combined read/write offset is the read offset plus the write
offset. A positive write offset is a writer that puts the audio late, so the
burn sends the audio that much earlier. This is EAC's sign convention, so a
value from EAC means the same in OAC. OAC sets aside writer offsets saved by
OAC versions that stored the opposite sign, renaming them `.unreadable`, and
does not reinterpret them. Enter the drive's write offset again.

Importing EAC drive settings does not carry a write offset over. A saved EAC
drive record does not establish the drive and firmware a writer correction is
saved for, and preferences have no setting for it. The import notes name a
nonzero value, so the user can measure or enter it for the drive itself.

Virtual media insertion is under **Virtual disc** in both windows, separate
from the ordinary task controls. It still uses the same recorder operations.

## Architecture and reference

- `core/writing/copying.py` maps disc positions to source-image slices.
- `application/writing/copying.py` coordinates discovery, extraction and writing;
  `copy_storage.py` owns retained-file validation and disposal.
- `core/writing/offset_test_disc.py` generates EAC's test audio and finds its
  marker independently of Qt, devices and files. Application calibration owns
  test receipts and reader sessions; `devices/writing/offsets.py` owns
  per-drive CFG storage.
- Copying and calibration share recorder controls and cancellable worker handling.
  Authoring, copying and calibration use the same writing service, PCM preparation,
  device ownership and read-back comparison.

## Validation

The virtual recorder implements independent physical write displacement and read
correction. Tests cover positive, negative and zero corrections, then burn with
the measured correction and compare the complete audio. Copy tests exercise
single-drive swaps, separate recorders, preserved gaps/indices/flags, failed
burns, restart, changed retained files and cancellation. Qt tests exercise real
virtual metadata acquisition, copy/read-back and calibration/save workflows.

Copies with a read offset use the virtual drives with a ±47 sample correction.
Where the lead-in or lead-out is unavailable, the expected image is the authored
audio with 47 silent samples at that end; where the lead-out is readable, it is
the authored audio unchanged. `demo/catalog.py` also authors the short test
disc with its first track at sector zero, the layout of most pressed discs. It
has audio at both edges and a drive that returns no positions before sector
zero. That disc has no frozen service responses for its TOC, so tests read it
through the simulated drive, and the virtual workspace does not offer it.

These are deterministic software checks. No physical CD was written for this
milestone. Real drive offset signs, firmware behavior, physical boundary coverage
and recorded subchannel fidelity still need hardware validation.
