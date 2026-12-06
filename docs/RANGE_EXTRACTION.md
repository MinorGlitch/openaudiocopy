# Range and index-based extraction

**Action → Copy Range → Uncompressed / Compressed** discovers missing gap
boundaries, opens the range selector, then asks for a filename with **Save
Waveform**. Both displayed endpoints are inclusive sectors; the core receives
an exclusive end. As in EAC, each end stops 50 sectors short of the other, so a
range is at least 51 sectors (about 0.7 seconds) long. Times read h:mm:ss.ff.
Play, Pause and Stop use the shared playback service and configured sample
correction. **Scan back** and **Scan forward** are EAC's scan toggles: while
one is on, playback jumps five seconds every half second, as the main window's
scan buttons do. Below the totals, **Play Position**, **Track** and **Relative
Timepos** say where playback is, the last counted from the track's INDEX 01. Accepting waits for audition to release the drive before extraction.
Closing the application cancels pending continuations, including Save As.

Snap Track selects the nearest audio INDEX 01 for a start, or the last sector of
a TOC track for an end. Snap Gap selects a detected effective track end (the next
pregap start); end snapping selects the preceding sector. The first audio region
includes known hidden audio. The range selector starts at LBA 0;
[Hidden Audio Before Track 1](HTOA.md) also discovers and copies supported
negative positions. Data, intersession space and unknown audio
boundaries cannot be included. A range may cross adjacent audio tracks.

The chosen basename is used directly, in the chosen folder: the WAV file, or
the first preset's file beside it with its own extension; Keep WAV also writes
`basename.wav`. An additional preset writes `basename.<extension>` in the same
folder, or in its own folder template below the chosen folder, as in a track
extraction ([Output folders](AUDIO_OUTPUT.md#output-folders)). The log and
native manifest use the same basename; presets sharing a folder share its
`basename.log`, and a preset in its own folder has its own there. Two presets
with one extension in one folder are refused before reading, as are existing
files. Temporary
working and repair audio belong to the extraction, even when several selections
share a destination folder.

**Copy Selected Tracks Index-Based** discovers gaps and higher indices, then
writes each checked audio track's nonempty INDEX 00, 01 and higher segments,
including confirmed negative INDEX 00 positions. The
last segment ends at the next pregap start or audio-session end. Each track owns
its pregap independently of the normal gap-handling preference. Track-number
naming tokens include the index: `01.00 - Title.wav`, `01.01 - Title.wav`,
`01.02 - Title.wav`. A naming scheme must contain a track-number token. Encoded
files retain the real track number and a separate INDEX tag. Neither selection
mode automatically creates a CUE sheet.

## Shared pipeline and results

`planning/selection.py` resolves boundaries; `OutputSpan` describes each file's
source interval. `planning/batches.py` groups files sharing a track, and
`extraction/routing.py` distributes one corrected stream to those files. The
existing sequential/secure reader, offset correction, checksum calculation,
encoder queue, publication, repair and saved-output audition remain in use.
There are no synthetic tracks or selection-specific reading algorithms.

A continuous range assigns audio according to TOC track boundaries for track
verification. It never reads additional program audio just to complete a track's
checksum. Complete tracks can use AccurateRip; partial tracks remain Incomplete.
CTDB verification/repair requires complete program coverage. Index extraction
retains the existing track verification reads, including following pregap
context, while writing that pregap only to its own index file. Per-file CRCs and
source mappings remain in the native manifest. Partial-range results do not
replace the main grid's whole-track CRCs.

Human logs use EAC's range section and whole-range Test/Copy CRCs. Index results
use Track / Index headings followed by verification of the actual TOC tracks.
They omit fabricated peak, quality and speed measurements. Original read results
is preserved when a later CTDB repair replaces output files.
