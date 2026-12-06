# Range and index-based extraction

**Action → Copy Range → Uncompressed / Compressed** discovers missing gap
boundaries, opens the range selector, then asks for a filename with **Save
Waveform**. Both displayed endpoints are inclusive sectors, and the core
receives an exclusive end. As in EAC, each end stops 50 sectors short of the
other, so a range is at least 51 sectors, about 0.7 seconds, long. Times are
shown as h:mm:ss.ff. Play, Pause and Stop use the shared playback service and
the configured sample correction. **Scan back** and **Scan forward** are EAC's
scan toggles. While one is on, playback jumps five seconds every half second,
as with the main window's scan buttons. Below the totals, **Play Position**,
**Track** and **Relative Timepos** say where playback is. **Relative Timepos**
counts from the track's INDEX 01. Once the user accepts the range, extraction
waits until audition releases the drive. Closing the application cancels
pending continuations, including Save As.

Snap Track selects the nearest audio INDEX 01 for a start, or the last sector
of a TOC track for an end. Snap Gap selects a detected effective track end,
which is the start of the next pregap. For an end, it selects the sector before
it. The first audio region includes known hidden audio. The range selector
starts at LBA 0. [Hidden Audio Before Track 1](HTOA.md) also discovers and
copies supported negative positions. A range cannot include data,
intersession space or unknown audio boundaries. It may cross adjacent audio
tracks.

The chosen basename and folder are used as given. They name the WAV file, or
the first preset's file with that preset's extension. Keep WAV also writes
`basename.wav`. An additional preset writes `basename.<extension>` in the same
folder, or in its own folder template below the chosen folder, as in a track
extraction; see [Output folders](../output/AUDIO_OUTPUT.md#output-folders). The
log and the native manifest use the same basename. Presets that share a folder
share its `basename.log`, and a preset in its own folder has its own
`basename.log` there. Before reading, OAC refuses two presets with one
extension in one folder, and any output file that already exists. Temporary
working and repair audio belong to the extraction, even when several
selections share a destination folder.

**Copy Selected Tracks Index-Based** discovers gaps and higher indices. It then
writes each checked audio track's nonempty INDEX 00, 01 and higher segments,
including confirmed negative INDEX 00 positions. The last segment ends at the
next pregap start or at the end of the audio session. Each track keeps its own
pregap, whatever the normal gap-handling preference. Track-number naming tokens
include the index: `01.00 - Title.wav`, `01.01 - Title.wav`,
`01.02 - Title.wav`. A naming scheme must contain a track-number token. Encoded
files keep the real track number and a separate INDEX tag. Neither selection
mode creates a CUE sheet automatically.

## Shared pipeline and results

`planning/selection.py` resolves boundaries, and `OutputSpan` describes each
file's source interval. `planning/batches.py` groups files that share a track,
and `extraction/routing.py` distributes one corrected stream to those files.
Range and index extraction use the same sequential or secure reader, offset
correction, checksum calculation, encoder queue, publication, repair and
saved-output audition as track extraction. They add no synthetic tracks and no
reading algorithm of their own.

For track verification, a continuous range assigns its audio to tracks by the
TOC track boundaries. It never reads extra program audio only to complete a
track's checksum. Complete tracks can use AccurateRip, and partial tracks stay
Incomplete. CTDB verification and repair require complete program coverage.
Index extraction keeps the track verification reads, including the context of
the following pregap, and writes that pregap only to its own index file. The
native manifest keeps per-file CRCs and source mappings. Partial-range results
leave the main grid's whole-track CRCs unchanged.

Human logs use EAC's range section and whole-range Test/Copy CRCs. Index
results use Track / Index headings, followed by verification of the actual TOC
tracks. They contain no fabricated peak, quality or speed measurements. When a
later CTDB repair replaces output files, the original read results are kept.
