# Virtual CD workspace

Audio editing and spectral inspection work offline. Open any extracted virtual
WAV/FLAC in **Tools → Process WAV**, or choose **File → Open example audio** in
the editor for tones, a sweep, noise, DC offset, clicks and silence. Comparison
results and Possible Errors also offer Inspect audio, which opens the saved
output. The example uses the normal editing, playback and saving services, and
every processing result comes from them. See
[AUDIO_EDITOR.md](../editor/AUDIO_EDITOR.md).

Start with `uv run openaudiocopy --virtual-disc`, or use
**Help → Virtual CD drive…**. The old presentation-only demo now opens this same
workspace. Choose an album and condition in the dialog. Reload it to reset a
fault or reinsert a removed disc.

| Disc | Audio tracks | Duration | Purpose |
| --- | ---: | ---: | --- |
| Open Horizons | 12 | 53:47 | Realistic album, selection, naming and progress |
| Open Horizons · short test disc | 6 | 1:27 | Quick complete extraction and repair |
| Night Sessions · short test disc | 6 | 1:33 | Different TOC for offset calibration |
| Open Horizons · CD Extra | 6 + data | 1:27 audio | Audio lead-out and separate data session |
| Open Horizons · first track at sector zero | 6 | 1:27 | No first pregap, as on most pressed discs; CD copy from sector zero |
| EAC Offset CD · test CD written 30 samples late | 1 | 28:53 | EAC's offset test CD, for Drive Options' read offset detection |

The audio is quiet, generated stereo chords. It contains no commercial
recordings.

To exercise continued numbering offline, load the short Open Horizons disc and
set **First track number** to 10. Load Night Sessions and click **Continue from
last track number**. Its six tracks display 16 to 21. Extract a track to check
the same number in its filename and tags. Verification still uses the original
disc track. The virtual workspace remembers this history separately from real discs,
including across application restarts.

Each disc includes a four-second first pregap, two-second gaps before some tracks,
and an INDEX 02 in track 3. Gaps start unknown. **Detect Gaps** reads actual
subchannel packets. The sector-zero disc has the same tracks and gaps, but its
first track starts at sector zero, without a pregap. On that disc the
hidden-audio conditions place no audio before the first track. The two gap
read-error conditions damage sector 90 of track 1 instead, as the ordinary
read-error conditions do (`tests/demo/test_gap_silence_demo.py`). The CD Extra
disc supplies its data track's authored indices explicitly, because the current
bounded hardware search cannot discover a later session's first pregap. The
audio session still uses normal discovery.

Virtual audio reads now take time according to the selected drive speed: 1× reads
75 sectors per second, and 4× reads 300. Sequential commands add 1 ms. Seeks and
single-sector commands add 8 ms. A fully cached read takes 0.1 ms. A partially
cached command still takes the time to traverse its whole requested interval.
Failed audio commands add 250 ms of simulated internal retry time. These are
deterministic simulation parameters. They do not come from measuring a
particular physical drive.

The virtual drive has eleven read rates from 1× to 48× and answers a request
for any other with its next rate at or above it, as a physical drive does.
**Detect Read Features** finds them, and **Speed selection** then lists them.

Automatic speed changes affect subsequent read times. Secure rereads, Test & Copy,
processing and encoding also take time, so the measured extraction speed is normally
below the selected drive speed. Playback still runs at the audio's normal rate.
`OPENAUDIOCOPY_VIRTUAL_FAST=1` skips bulk timing and failure delays for
automated tests. It keeps single-sector cache-probe latency.

Use the ordinary controls for:

- **Tools → Print Disc Label...**: the album's cover and a frozen Cover Art Archive
  picture of its disc, finding the disc in it, export, and printing to a PDF. See
  [disc labels](../writing/DISC_LABELS.md).
- **Tools → Record WAV / Loop Record WAV**: clocked virtual input, rolling history,
  pause/resume, input meters, optional listening, saving, editor handoff and output
  presets. Recording's condition selector includes disconnection and input overrun.
  See [recording](../tools/RECORDING.md).
- Disc playback, pause, seeking, track navigation, scanning and range preview.
- Track/image WAV extraction, gap policies, CUE export and cancellation.
- The cancel and skip questions, results at the end of a run, and shut down,
  restart or hibernate when finished, which only reports what would happen.
- The naming scheme's folders, Character Replacements and the question before
  overwriting existing files.
- Saved WAV/FLAC image splitting through **Tools → Split WAV By CUE Sheet**.
- Secure reading, C2 reads, Test & Copy, checksum history and extraction logs.
  With C2, a block needs one read without C2 pointers. With C2 disabled in the
  virtual drive's settings, it needs two identical reads. Any other outcome
  starts rereading. Both configurations can be checked against the frozen
  offline verification data.
- FLAC presets, external executable selection, tagging, artwork and output naming.
- The ID3 Tag and Comment pages: MP3 tags in every ID3 version, the comment
  choices and the cover file in the album folder.
- Command-line encoders and Test Encoder. They run the program you choose. The
  tests use the bundled FLAC program as a command-line encoder.
- Peak analysis and optional normalization through **EAC Options → Normalize**.
  The quiet generated chords exercise gain. Verification still checks source
  audio. See [normalization](../output/NORMALIZATION.md) for track, image, range,
  index and catalog behavior.
- Metadata lookup with two release candidates and different covers, local library
  lookup/editing, profiles and imports.
- AccurateRip lookup, drive offset lookup/calibration, CTDB verification and repair.
- Drive capability detection and persistence, including a simulated FIFO cache.
- A/B/C gap and index retrieval, all accuracy settings, automatic selection and
  per-drive overrides through **Drive Options → Gap Detection**. Methods B and C
  generate position observations through the same hardware-session interface as
  native adapters, and those observations still pass calibration and boundary
  validation.

The full album and both short discs have distinct TOCs and at least six tracks,
so all three can be used for the existing offset-calibration workflow. The
simulated correction is zero.

**EAC Offset CD** is EAC's offset test CD, as if written by a writer whose
write offset put the audio 30 samples late. The workspace generates its PCM on
demand. It has no metadata, CD-Text or AccurateRip records. With it loaded,
**Drive Options → Offset / Speed → Detect read sample offset correction...**
shows "Found CD : EAC Offset CD" and "Sample Offset : +30".
**Configure drive offset...** shows **Measure with offset test CD**, which finds
the passage and reports +30. That value is the combined read and write offset of
that writer and the zero-offset virtual drive
(`tests/demo/test_offset_test_cd.py`). A manual change to the correction changes
extraction for real, so it can produce verification mismatches on purpose.

## Conditions

- **Clean disc:** independent, accurate reads.
- **Gap boundaries without position frames:** a catalog frame lies on the
  second track's pregap boundary. Another lies on the last sector before the
  third track, which has no gap. Two lie across the fourth track's boundary.
  Detect Gaps places the second track's INDEX 00 within one sector, gives the
  third track no pregap and leaves the fourth track's gap undetermined.
  Extraction then treats that track as having no gap and says so. Methods B
  and C repeat the previous position on those sectors and give the same result
  (`tests/demo/test_gap_boundaries.py`).
- **Data track after the audio · unreadable pregap positions:** a data track
  follows the audio in the same session, as on a mixed-mode disc. It begins at
  the album's lead-out, so every audio track keeps its TOC position and the
  album's metadata still describes the disc. Its pregap takes the last 225
  sectors of the final audio track: 75 recorded as audio and silent, then 150
  recorded as data. The drive delivers no subchannel in that pregap and has
  no position commands, so Detect Gaps with Method A finds every audio gap
  and leaves the data track's pregap open. Extraction then ends the final
  audio track 150 sectors before the data track and warns that this end is
  assumed. It never asks for a data-coded sector, which the simulated drive
  refuses as audio. AccurateRip and CTDB are unavailable for this layout
  (`tests/demo/test_data_after_audio.py`). This condition leaves the CD Extra
  album, which already has a data track, unchanged.
- **Damaged and stale gap positions:** one program-area Q packet has a damaged
  address bit and keeps its original CRC. Another reports an earlier sector
  until the drive has read 400 subchannel sectors elsewhere. A real drive does
  this when it settles in the wrong place and answers repeats from its buffer.
  Detect Gaps uses the normal calibrated reader to reject stale packets and
  confirm the recoverable address before locating the boundaries. The first
  sector of the fourth track's pregap fails its checksum in the same buffered
  way. Detect Gaps reads elsewhere and then reads it again, so it still places
  the gap exactly, also at Inaccurate.
- **AccurateRip matches other pressing offsets:** clean audio matches frozen
  AccurateRip v1 responses at +47 and −113 samples. Extraction and saved-rip
  verification report both. Drive correction and output audio stay unchanged.
  See [pressing-offset verification](../verification/ACCURATERIP_PRESSINGS.md).
- **Hidden audio before track 01:** a two-second chord between silent margins in
  the first pregap. F3 discovers and tests gaps. Play gap auditions the chord.
- **Read damage:** see [Read damage conditions](#read-damage-conditions).
- **Disc removed during reading:** removal invalidates the loaded media identity.
- **Drive with an audio cache:** a 16-sector FIFO reuses audio. Run Drive Features
  to measure and save cache handling. Until a configuration is saved, extraction
  uses the simulator's explicit cache-bypass support. Under host load, timed
  measurements can be inconclusive. The simulator does not force a detection
  result.
  With a saved displacement rule, secure extraction reads in sweeps and clears
  the cache only where each track begins (`tests/demo/test_cache_sweeps.py`).
- **Drive without accurate stream:** every audio command begins up to 40
  frames before or after its address, by an authored table of sixteen
  distances that add up to zero. The workspace declares the drive as needing
  aligned reads, without C2. Secure extraction aligns every command and takes
  its position from trial reads where a track begins after silence. It
  delivers the album's own audio, which the frozen AccurateRip and CTDB data
  confirm for Copy and for Test & Copy
  (`tests/demo/test_no_accurate_stream.py`). The manifest records the shifts.
  The log reports `Utilize accurate stream : No`. Burst mode does not align
  commands on this drive and returns shifted audio. Paranoid mode delivers the
  album's own audio too. Fast mode lines each read up with the one before it.
  It delivers continuous audio, placed as a whole where the track's first read
  began (`tests/demo/test_read_modes.py`).
- **Disc absent from verification databases / Verification services unavailable:**
  these produce the matching verification results while metadata and artwork
  stay available.
- **AccurateRip record without confirmations / AccurateRip records of different
  audio:** frozen AccurateRip answers that
  `scripts/build_accuraterip_variant_demo.py` derives from the clean disc's
  answers. In the first condition, the third track's records keep their
  checksums but have no confirmations, so the log reports that track as not
  present in the database. In the second, every record holds other checksums,
  still confirmed, so no track can be verified as accurate. The drive and its
  audio are unchanged. See [extraction logs](../extraction/EXTRACTION_LOGS.md).
  `tests/demo/test_eac_log_scenarios.py` and the frozen reference logs in
  `tests/demo/fixtures/eac_logs/` use these conditions.

The simulated drive returns audio from the requested position, except in the
**Drive without accurate stream**, **Drive loses its position in one block**
and **Scratch that makes the drive skip back one turn** conditions. It supports
C2 payloads and provides direct cache bypass in the cached scenario. The
workspace applies these known features through the ordinary hardware-drive
configuration interface. It does not create a detection record or change
physical-drive defaults. Explicit user choices and conclusive detection results
take precedence. Inconclusive Auto results keep the adapter's guarantees, also
after reload.

## Read commands and disc edges

The virtual drive behaves like most modern drives. It reads audio with READ CD
(Read command MMC 1 to 4) and with READ(10), and refuses the Density and vendor
commands as unsupported. It reads the whole first pregap before sector zero,
from sector −150: its subchannel reports track 1 INDEX 00 there, and its audio
is digital silence. The TOC it reports does not change. It refuses every read
at or past the lead-out. The connection records the read command in use, and
the backend lists every command a session asked for, accepted or not
(`tests/demo/test_drive_reads.py`).

On the default drive, **Hidden Audio Before Track 1** and Copy CD confirm the
first pregap back to sector −150, and a CD copy includes those 150 silent
sectors. Program audio and the frozen AccurateRip and CTDB responses are
unchanged, as no verification range reaches before sector zero.

These conditions change only what the drive reads. They use the short albums'
ordinary audio and verification data:

- **Drive that reads nothing outside the tracks:** refuses subchannel and audio
  before sector zero and past the lead-out. Hidden-audio checks stop at sector
  zero and say why. On **Open Horizons · first track at sector zero** a CD copy
  starts at sector zero and the recorder writes the prefix as silence.
- **Drive that reads the first pregap only from sector −100:** refuses
  subchannel and audio before sector −100, as a USB drive did with a pressed
  CD. Hidden-audio checks confirm the pregap from −100 and report the 50
  sectors before it as unchecked.
- **Drive that reads past the lead-out only with Read command D8:** also
  accepts D8, and reads up to 75 sectors past the lead-out only while D8 is
  the read command. With D8 it returns no C2 error pointers, as only READ CD
  does. Otherwise it behaves like the default drive.
- **Older drive that reads only with Read command Density:** refuses READ CD
  and READ(10), so every audio read fails until a Density method is chosen.
  It reports no C2 support. Its subchannel and edges are those of the default
  drive.

The last two drives have their own drive models, so a read command chosen for
one does not carry over to the others. **Lead-in recovery** and **Lead-out
recovery** drives, and the three hidden-audio conditions, read both edges with
every command they accept. The two **Unavailable** edge conditions read nothing
outside the tracks.

## Read damage conditions

Each condition changes what the drive returns for a few sectors of the first
track. The album's audio and the frozen AccurateRip and CTDB responses stay
those of the clean disc. Reads are counted per drive session. Test and Copy
share one sequence, and the next job starts a new one. The outcomes below are
for Secure mode at Medium error recovery quality, which allows three rereading
rounds of 16 commands. Secure reading works in blocks of 20 sectors, and each
command also repeats the last two sectors of the block before it. A job that
delivers a suspicious position ends that track with `Copy finished` and the log
with `There were errors`. Every later track is still extracted.

| Condition | What the drive does | What secure reading reports | AccurateRip and CTDB |
| --- | --- | --- | --- |
| Recoverable read errors | The first read of one sector has a wrong sample and a C2 pointer. Later reads are clean. | One round settles the block: `Recovered by rereading`, no suspicious position, `Copy OK`. | Verified. |
| Scattered sample damage · suspicious positions | Four stereo frames in each of 32 consecutive sectors have one wrong byte on every read, a different byte each time, with C2 pointers. | No frame value reaches a majority, but each byte does. The audio is correct and those frames are suspicious positions. | Verified. The databases confirm the audio. |
| Different wrong bits on every read · suspicious position | One sample has a different wrong bit on every read, with a C2 pointer. | Neither the frame nor its byte reaches a majority. The bit vote returns the correct sample. One suspicious position. | Verified. The databases confirm the audio. |
| Matching errors in the first two reads | The first two reads of one sector return the same wrong sample without a C2 pointer. Later reads are clean. | The wrong sample is delivered without rereading: `No C2 errors detected`, or `Consistent reads` with C2 disabled. `Copy OK`. With C2 disabled, Test & Copy gives different Test and Copy CRCs, because Copy reads the sector afterwards. | Track 1 does not match. CTDB repair restores the sample. |
| Repeated wrong values outvote correct reads | The first read of one sector is wrong and has a C2 pointer. Then three reads in four return the same wrong sample without one. | The round confirms the wrong value with 12 of 16 reads: `Recovered by rereading`, no suspicious position, `Copy OK`. | Track 1 does not match. CTDB repair restores the sample. |
| Concealed by the drive | Two sectors hold frames the drive cannot correct. One sample of every 24th frame, the channel alternating, is returned as the floor of the mean of its neighbours, with C2 pointers on exactly those bytes. Each visit of the drive to the sectors conceals other frames: the second command of a visit and every fifth after it return the true audio, the others the visit's concealment. Test and Copy are separate visits. | With C2 disabled, the vote confirms the concealment, 13 reads of 16, as on a real drive: `Recovered by rereading`, no suspicious position, `Copy OK`, `No errors occurred`. Test and Copy CRCs differ; the OpenAudioCopy section, the manifest and the extraction summary say `Test and Copy differ at 0:00:01 (sectors 380–399)`. With C2 enabled, only flagged reads hold the concealed values, so they stay unconfirmed: `Suspicious position 0:00:01`, `Copy finished`, `There were errors`. | Track 1 does not match. |
| C2 pointers on sound audio | Every read of the first track returns the true audio with a C2 pointer on the same byte of each sector. | With C2 disabled, nothing: `Consistent reads`, `Copy OK`. With C2 enabled, every frame confirmed only by flagged reads is suspicious, so the whole track is reread and reported: `Suspicious position 0:00:00 - 0:00:11`, `Track quality 2.0 %`, `There were errors`. Examine C2 Feature gives `Probably not C2 capable`. | Verified. |
| Persistent damage · CTDB repair | Every read of one sector returns the same wrong sample without a C2 pointer. | Nothing. The block is delivered without rereading, and the track ends with `Copy OK`. | Track 1 does not match. CTDB repair restores the sample. |
| Drive loses its position in one block | Every command that includes one sector returns audio from 150 samples later. | The block never continues the audio before it. After three rounds it is delivered as read. It and the whole block before it are reported as out of step, because nothing shows which of the two is displaced. The log writes them as a timing problem. | Track 1 does not match. CTDB repair restores the block. |
| Scratch that makes the drive skip back one turn | One command in three that includes one sector, starting with the first, continues from that sector with audio from 5,330 samples earlier, one turn of the disc at that radius, and flags a C2 pointer there. | One round outvotes the five skipped rereads: `Recovered by rereading`, no suspicious position, `Copy OK`. A warning says that 5 reads returned audio from one turn of the disc away and points to a scratch or dirt. The manifest records the distances. | Verified. |
| Unreadable sector | Every command that includes one sector fails. | The block's commands fail, so it is read sector by sector. That one sector is delivered as silence and reported as a suspicious position. The rest of the block is read. Reading continues with the next block. Burst mode has no rereading, so there the job fails. | Track 1 does not match. CTDB repair restores the block. |
| Recoverable gap read errors | As Recoverable read errors, in the first pregap. | Gap testing reports silence. An image, which starts with that pregap, reports `Recovered by rereading`. | Verified. |
| Unreadable gap | As Unreadable sector, in the first pregap. | The first gap is inconclusive and later gaps are still measured. An image has a suspicious position there; the silence delivered is what the pregap holds. | Verified. |

For repair, select all tracks and use image extraction or append gaps to the
previous track, so that the whole disc is covered. The original Test and Copy
results stay in the log after a repair.

**Read errors that improve at lower speed** and **Drive rounds speed requests**
make one sector, 90 sectors into the first track, unreadable above 8×.
**Recurring read errors at higher speeds** does the same in every track. With
**Allow speed reduction during extraction** the job lowers the speed before a
block is reread, and again after each round that does not help. Every reduction
takes the highest rate the drive confirmed at or below half the current one.
From the drive's automatic 48×, the reductions are 24×, 12× and 6×. Two rounds
fail and the third recovers the block, with no suspicious position and verified
audio. The
rounding drive confirms no 12×, so it goes from 24× to 8× and recovers in the
second round.

Low quality has a single round and therefore a single reduction, to 24×. The
block is then delivered as silence and reported as a suspicious position, as it
is at any quality without speed reduction. Selecting a speed of 8× or lower
avoids the errors altogether. **Drive ignores speed requests** and **Drive speed
control unavailable** have no read damage. See
[drive speed](../drives/SPEED.md#offline-validation-and-limits).

Example for a quick repair check:

```sh
uv run openaudiocopy --virtual-disc --virtual-album quick --virtual-condition damaged
```

The normal metadata adapters, HTTP/cache abstraction, verification parsers and
repair engine consume bundled responses. A closed transport rejects unknown
requests and has no network fallback. Confidence values are synthetic
demonstration values. They do not come from public submissions. The main window
identifies the virtual workspace, and logs identify the virtual drive and
OpenAudioCopy.

MusicBrainz, AccurateRip metadata, CUETools DB, GNUDB and GD3 all work through
their ordinary adapters in this workspace, including offline search, release
selection, covers and native library saves. CTDB, GNUDB and GD3 offer two
editions to exercise selection. GD3 retrieves details only for the selected
edition. The demo uses synthetic account details that stay inside the closed
transport. It never uses the GD3 account saved in GD3 Options. EAC
compatibility mode works there too. All CTDB metadata search modes have saved
responses. Submit CD Information works here too. A GNUDB submission gets GNUDB's
frozen acceptance from the closed transport, which keeps what was sent. A
whole-disc rip's CTDB submission gets the server's success answer the same way,
so the log's `Submit result:` line and the review window work offline. The
edited quick album's record goes as revision 1 of its saved GNUDB record. For
MusicBrainz, the workspace shows the attach link and opens no browser, so the
synthetic TOC never leaves the workspace.
`scripts/build_demo_metadata.py` regenerates these fixed metadata responses from
the authored album fixtures without reading PCM or contacting a service. The
full fixture builder runs it after rebuilding each album's base responses.

The workspace is stored in `virtual-workspace/`, beside `current.cfg`, with a
separate library, response cache, offset records, capability records and
gap-method settings. Metadata edits and imported records persist there. Ejecting
or loading a physical drive restores the normal services and library. General
application profiles and settings remain usable. Output files are real, and the
workspace writes them to the folder you choose. A full album needs roughly
570 MB for uncompressed audio, plus working space for Test & Copy, encoding or
repair. The short albums need about 16 MB each for uncompressed audio.

The desktop uses one workspace service owner for both physical and virtual
encoding queues and extraction catalogs. The owner keeps their stored data
separate. Results retain the services that produced them even after a workspace
switch. Closing the application cancels active work in all opened workspaces
before closing their services. Interrupted jobs retain their ordinary restart
state.

A virtual-disc selection made while workspace work is active remains pending.
This includes startup cleanup of saved encodings. The selection runs after that
work releases the services and playback releases its source. A newer virtual
selection replaces the pending choice. Clearing the disc or loading another
drive cancels it. A cancelled close prompt preserves the request, while a
completed shutdown discards it. A cleanup failure keeps its normal report and
recovery files. It does not silently discard the requested workspace selection.

Playback uses the normal source and Qt audio-output adapters. Listening
exercises the selected read-fault scenario. It does not run secure recovery or
verification. Commands still marked unimplemented remain unavailable, and the
workspace does not simulate them. See [playback and audition](../tools/PLAYBACK.md).

## Silence trimming

Enable **EAC Options → Extraction → Delete leading and trailing silent blocks**.
On the short Clean disc, ordinary track extraction removes silent boundary
sectors from appended pregaps. Index extraction includes fully silent files that
become valid empty outputs. Image and CUE extraction preserves its timing.
AccurateRip and CTDB still verify the source against frozen offline responses.
Repair renders through the same processing pipeline. The full album and CD Extra also support this
setting. See [the exact rules](../extraction/SILENCE_TRIMMING.md).

## CUE sheets

Every **Create CUE Sheet** command and CUE-writing extraction works with the
virtual disc, including **CUE sheet text encoding** (UTF-8, UTF-8 with a byte
order mark, or ANSI) and enabled output presets. The short test disc has a
first pregap, gaps and an INDEX 02, so the four EAC layouts differ. Scenarios
cover hidden audio before sector 0 (**Extended first-track hidden audio**), a
first pregap confirmed only part of the way back (**Partially discoverable
hidden audio**) and missing offset samples at the disc's start (**Unavailable
lead-in · −47 sample correction** with the disc starting at sector 0).
`tests/demo/test_cue_sheets.py` reads each sheet back independently and checks
every index against the written audio and the authored disc. One frozen
reference sheet per layout is in `tests/demo/fixtures/cue_sheets`. See
[the CUE format](../output/AUDIO_OUTPUT.md#cue-sheet-format).

## Output folders, logs and presets

Rip the short test album with presets in Compression Options → Output Presets
to see [where each output set goes](../output/AUDIO_OUTPUT.md#output-folders).
These cases cover the rules:

- one preset without WAV files;
- **Keep WAV files beside the encoded files** with one preset;
- FLAC and MP3 in one folder, whose log holds both reports after EAC's
  separator;
- an MP3 preset with its own folder template, which gets its own log, CUE sheet
  and playlist there;
- two presets with one extension in one folder, or a WAV preset with kept WAV
  files. Planning refuses both before the drive is read.

Images and ranges follow the same rule. The cases need no hardware or network.
The virtual drive and the bundled encoders write real files.
`tests/demo/test_output_layout.py` runs each case through the application's
task catalog and checks every file, every appended report's checksum, the CUE
sheets' FILE lines, the playlists and the manifest.

## CUE splitting

Create a WAV or FLAC image and CUE from the short Clean disc, then open the saved
sheet through **Tools → Split WAV By CUE Sheet**. All four modes use the actual
saved audio, shared processing and encoder queue. Corrected gaps and individual
indices retain the first stored pregap. With Gaps starts at INDEX 01. The
authored INDEX 02 supplies an additional individual-index output. Rewritten CUEs
can be opened again without a disc loaded. The full album and CD Extra audio
session also work. Automated round trips compare samples with the independent
generated album source. They never derive expected results from the split
output. See
[CUE import and image splitting](../tools/CUE_SPLITTING.md).

## Audio comparison

Choose **Create audio comparison examples…** in the Virtual CD drive dialog.
It creates a new folder with short WAV/FLAC clips and a README describing exact
matches, a +47-sample offset, damaged samples, a shortened file and silence.
Open the pairs with **Tools → Compare WAVs**, then audition the listed regions.
This uses the normal file reader, comparison service and playback output without
network access. Real extractions and split outputs from the virtual albums work
through the same command. See [audio comparison](../tools/AUDIO_COMPARISON.md).

## Saved extractions and encoding recovery

Use the short Clean album with WAV or compressed presets. Start Test & Copy,
cancel during a read, close the app and reopen the same virtual workspace. Open
**Tools → Saved Extractions**. You can view the stopped extraction and discard
its working files. Reading cannot be resumed, so extract the album again. The
window offers **Resume** only when encoding, publication or cleanup of fully
read audio is unfinished. See
[saved extractions](../extraction/RESUMABLE_EXTRACTION.md).

Standalone conversion and splitting use **EAC → Compression Queue Control
Center**. Convert previously extracted virtual-disc WAV files, interrupt the
queued work and reopen the virtual workspace to resume it. CUE publication
waits for every referenced output. Both catalogs are separate from real-drive
data. These scenarios require no network connection.

## File conversion

Extract WAV tracks from the short Clean album, then use **Tools → Compress WAVs**
to convert them with the configured FLAC presets. Open those results with
**Tools → Decompress** to return to WAV, and compare either pair with **Compare
WAVs**. Full-album tracks, image audio and the generated comparison examples work
through the same commands. The original audio stays unchanged. The preview and
receipt list the tags and artwork that plain WAV loses. Interrupted jobs resume
from the virtual workspace's separate Compression Queue. No service lookup or
special conversion algorithm is used. See [file conversion](../tools/FILE_CONVERSION.md).

## Maintenance

`demo/catalog.py` owns media geometry, `audio.py` supplies random-access PCM,
`disc_format.py` encodes TOC/Q data, and `backend.py` implements the same connection
interface as the OS adapters. `sector_damage.py` defines what each read damage
condition returns for its damaged sectors. `services.py` binds the closed
transport and cache. `workspace.py` composes these with native library and
drive-setting stores. `tests/demo/test_damage_scenarios.py` reads every damage
condition with an ordinary job and compares the result with the clean album.
`tests/demo/test_concealed_audio.py` reads the concealment by Test & Copy, with
and without C2, and compares it with the clean album concealed as documented.

After changing PCM or geometry, run `uv run python scripts/build_demo_data.py`.
It freezes AccurateRip checksums, CTDB syndromes and recovery planes, provider
records and original cover art in package resources. It is a development
operation. Loading a disc never runs it. The manifests include audio and
response SHA-256 values. The script keeps a frozen cover whose pixels are
unchanged as it is, because different Pillow versions encode the same image
differently. A new album also needs `scripts/generate_demo_disc_metadata.py` and
`scripts/build_pressing_demo.py`. These data test integration. Independent
upstream fixtures remain the source of algorithm-conformance expectations.

New features must support this workspace through the same application
interfaces. Add a condition or bundled response when needed. Test actual output
and state transitions. Never return predetermined successful UI results.

## MP3 output and file workflows

In Compression Options → Output Presets, add MP3 alongside FLAC. The bundled
LAME encoder and mpg123 decoder work offline for both the full album and short
scenarios. Compressed tracks, images and indices use the ordinary pipeline.
Source AccurateRip and CTDB verification stays separate from lossy output
validation. The
resulting MP3 files support audition, CUE splitting and Tools → Decompress.
`tests/mp3/test_demo.py` exercises mixed output and both verification services
through the closed demo transport. `tests/mp3/` covers settings, file workflows
and restart publication. Future codecs must follow these same interfaces.

Use **Tools → Edit Tags and Filenames…** on these saved FLAC/MP3 outputs to edit
repeated tags, replace artwork and rename files/folders from tags. Include a CUE
sheet explicitly to update its FILE references alongside a rename. This uses the
ordinary file service, without a drive or network connection. The offline batch
test extracts both codecs and checks that tag/name changes preserve their
compressed audio bytes. See [tag editing](../tools/FILE_TAGGING.md).

## Disc text and identifiers

Every album supplies frozen CD-Text, a catalog number and track ISRCs through the
ordinary hardware metadata methods. Use Database → Get CD Information From →
CD-TEXT to review them. Scenarios also cover English/French language selection,
absent information, damaged packs, conflicting codes, unsupported retrieval and
read errors. The CUE code setting exercises the same preparation used by hardware
extraction and standalone CUE export. See [disc metadata](../metadata/DISC_METADATA.md).

The same virtual album works with **Database → Export CD Information To → .CDT
File**. Export its accepted metadata, then use **Get CD Information From → .CDT
File…** to review the saved pack file. If the album has multiple genres, choose
the single value to export. The album's native tags stay unchanged. This is an
ordinary local-file operation and requires no network service.

For **Tools → Remove Gaps from TAO Images**, choose **Open example** while a
virtual workspace is loaded. It creates a short three-track WAV/CUE example in
the virtual workspace. Scan, select proposed removals and save a corrected
image. The same scanner and file pipeline handle real inputs. See [TAO image behavior
and limits](../writing/TAO_IMAGES.md).

[Disc-edge scenarios](../drives/OVERREADING.md#offline-virtual-workspace) cover readable
and unavailable lead-in/lead-out samples with authored ±47-frame drive shifts.

[Drive-speed scenarios](../drives/SPEED.md#offline-validation-and-limits) exercise
selected rates, spin-up, recurring high-speed errors, acceleration, rounded and
ignored requests, and unsupported controls through ordinary extraction and frozen
verification records.

## Disc and tray events

The main eject button now removes the virtual CD. Clicking it again requests
tray closing and reinserts the CD with a new insertion ID. In the virtual-drive
dialog, **Current virtual drive** provides Remove CD, Insert CD again,
Insert blank CD-R, Insert DVD, Disconnect drive and Reconnect drive. OAC reports
a blank CD-R or a DVD with the same messages that a real drive's answers
produce: "The CD in the drive is blank." and "The drive holds a DVD, not an
audio CD." Drive Options still belongs to the virtual drive. These commands
update the simulated hardware. The ordinary background monitor then updates the
main window.

The condition selector includes refused and unsupported tray commands. Extraction
tray locking and optional eject after successful reading use the same session
and command path as hardware. See [Media lifecycle](../drives/MEDIA_LIFECYCLE.md).

## ReplayGain

The short and full demo albums support ReplayGain through the ordinary output
pipeline. In Output Presets, select track scanning or treat the job's selected
files as one album. Extract to FLAC or MP3, then use Tools → ReplayGain to review
the saved files or enable Track/Album gain during playback. Everything runs
offline. See [ReplayGain](../output/REPLAYGAIN.md) for measurement and restart behavior.

## Saved-library workflows

Select **Library with incomplete metadata and alternate releases**, then use
**Database → Browse Database**. Search and filter the saved collection, queue a
provider lookup and review the changes. All five providers use frozen offline
responses for the bundled albums. The collection also includes an incomplete
import that cannot be looked up until its disc positions are known. Edits,
deletions and queued jobs remain in the isolated virtual library on reopening.
Native backup/restore and CSV/text export use the ordinary services.
See [Library management](../metadata/LIBRARY.md).

## Saved-rip verification and repair

Open **Tools → Verify Saved Rips…** and choose **Add virtual rip**. It generates
a normal WAV image and CUE with one damaged frame. Verify it, check the proposed
CTDB repair, then replace the reviewed files. Both services use the active
virtual album's frozen offline records. The same workflow accepts albums you
extracted from the virtual drive. See [saved rips](../verification/SAVED_RIPS.md) for layouts,
reports and restart behavior.

ALAC and Opus output presets use the same virtual-drive extraction and saved-file
workflows as FLAC and MP3, including offline validation, CUE reimport, metadata,
ReplayGain and playback. The new codecs use no separate demo encoder.
Extract virtual tracks as ALAC to exercise saved-rip verification and CTDB repair.

## Pre-emphasis

Select **Pre-emphasis on alternate tracks**, **Conflicting pre-emphasis
indications**, or **Pre-emphasis · subchannel unavailable**. Use
**Action → Detect Pre-emphasis…** to inspect the TOC/Q results and choose an
override. Playback, original and corrected output presets, CUE and ReplayGain
use the production paths. The frozen AccurateRip/CTDB answers still verify the
original PCM. See [Pre-emphasis](../extraction/PRE_EMPHASIS.md).

## Setup wizard

With a virtual album loaded, **OAC → Configuration Wizard** uses that workspace's
simulated drive and closed service transport. Detect read features, look up its
offset, assign a connection name, and identify it by opening and closing the
simulated tray. Drive names, capabilities and offsets remain separate from real
drives. Removing or disconnecting the virtual drive also exercises setup without
media or hardware. `--virtual-disc` skips the automatic first-run prompt. The
menu command remains available. See [setup](../drives/SETUP.md).

## First-track hidden audio

Use **Action → Hidden Audio Before Track 1…** with the hidden-audio scenarios.
The extended scenario supplies confirmed INDEX 00 down to −150. The partial
scenario stops subchannel access below −75 but preserves the discovered portion.
The unreadable-beginning scenario supplies valid Q while refusing negative PCM,
so analysis is inconclusive. On the other conditions the drive's own reach
decides: the default drive confirms the pregap back to −150, the partial-pregap
drive back to −100, and a drive that reads nothing outside the tracks keeps
ordinary hidden audio from zero. Program PCM and frozen verification
responses remain unchanged. These use the ordinary hardware session, analysis,
playback and extraction interfaces. See [HTOA.md](../extraction/HTOA.md).

## Writing a virtual CD

Tools → Write CD-R uses an isolated file-backed recorder in the virtual workspace.
Add virtual album prepares the currently selected full or short album in bounded
blocks. Insert virtual disc selects blank, insufficient-capacity, write-failure or
read-back-mismatch conditions. The ordinary authoring, preparation, native format
validation and PCM read-back comparison run unchanged. The layout editor's
playback, dragging, confirmations and Options... work the same way, through the
application's player. Quick and full erase, Display CD-R Information and Test
CD-R Capacity work on the virtual disc. It reports a synthetic manufacturer and
ATIP lead-in, and accepts a simulated write 7,500 sectors past its nominal
80 minutes. Saved CD-R types go to the workspace's own `cdr-types.json`, apart
from the list saved for real discs. This mode never issues physical writer
commands. The loaded virtual drive and the virtual recorder act as one burner.
The virtual drive's Drive Options apply to the virtual recorder: the Writer page
boxes, eject mode, overread and combined offset. The workspace saves every
drive's own Drive Options in its `drive-settings` folder, apart from those of
real drives. Detect Read Features finds overread on the lead-out scenarios and
refuses it on the clean ones. See [CD writing](../writing/CD_WRITING.md).

The virtual recorder keeps sessions. With **Close mode → Leave CD open**, the
disc stays open and reports its sessions, last track and next lead-in. The next
write adds a session, and read-back compares that session on its own.
**First track number to be written** numbers its tracks
(`tests/writing/test_sessions.py`).

The virtual recorder writes tracks shorter than four seconds and writes past a
disc's nominal capacity after EAC's questions, as libburn does on Linux. A
virtual disc accepts audio up to 100 seconds past its nominal capacity. Beyond
that, the write fails as it does on a full disc. **Insufficient capacity** inserts a
disc of one sector to reach that limit quickly (`tests/writing/test_write_limits.py`).

### CD copying and writer calibration

Tools → Copy CD reads the loaded virtual album through normal discovery, metadata
acquisition and extraction. Its saved image can be burned to the virtual recorder
and compared without a physical drive. Tools → Calibrate Writer Offset writes and
measures EAC's offset test CD with the same virtual recorder, and Drive Options →
Writer → Create Offset Test CD writes it with the typed offset. The recorder keeps
each written disc as a list of chunks, storing each distinct chunk once, so the
half-hour test CD takes little space. The default device has zero read and
write displacement. Deterministic tests also use positive and negative physical
offsets independently of the requested writer correction. Both windows
provide Insert virtual disc for another blank or a writing-failure scenario.
See [CD copying and calibration](../writing/COPYING_AND_CALIBRATION.md).

Load **Open Horizons · first track at sector zero** to copy a disc whose first
track starts at sector zero. The default drive reads its first pregap, so the
copy starts at sector −150. With **Drive that reads nothing outside the
tracks**, the copy starts at sector zero, and the recorder writes the prefix
before it as silence. With **Unavailable lead-in · −47 sample correction** the
drive cannot read below sector zero, so the copy has silence for the first 47
samples and says so (`tests/writing/test_copying.py`).

### Slow readable cache regions

The "Cached drive with a slow readable region" scenario delays successful uncached
commands that overlap 64 sectors starting 90 sectors into the first track. PCM
and C2 contents remain unchanged. It uses the ordinary virtual cache, transport
waits and hardware session, so cache planning learns the delay from real command
execution. `tests/demo/test_cache_timing.py` replaces only waiting and the clock to
verify relocation offline without sleeping. Fast virtual mode shortens the delay.
