# Extraction playlists

The `tools/playlist`, `tools/playlist_extended` and `tools/playlist_utf8`
preferences become one immutable `PlaylistSettings` request in the extraction
plan. Test-only extraction never creates a playlist.

Each output folder has one playlist, naming the files of its first preset
([Output folders](AUDIO_OUTPUT.md#output-folders)). The first preset's playlist
is in the album folder, and an additional preset's is in its own folder. Kept
WAV files and further presets of a folder have none of their own. Uncompressed
extraction produces a WAV playlist.
A playlist lists only the selected tracks and their actual output files, in
output order. An image has one entry per image file. Index files have separate entries
with their index numbers in the display titles. Ranges and catalog excerpts use
their rendered duration. No playlist duplicates an image for each source track.

Playlists use relative paths with forward slashes. A `./` prefix prevents names
beginning with `#` from becoming comments or directives. Extended playlists add
`#EXTM3U` and `#EXTINF` lines, with duration in whole seconds derived from the
completed output's PCM frame count. Trimming therefore changes the reported
duration. Text fields cannot introduce new directives through line breaks.

UTF-8 requests use `.m3u8` without a byte-order mark. Other requests use `.m3u`
and the platform text encoding chosen when the request is prepared. An
unrepresentable filename fails preparation with a message to enable UTF-8;
preparation does not change the name. The queue stores the encoding choice with
pending encoder work.

## Publication and restart

A playlist requires every planned member of its output set to be complete and
validated. A failed or cancelled set does not produce a partial playlist. A
fully completed preset in another folder may still have its playlist. Missing,
replaced or damaged files prevent publication. Ordinary extraction never
overwrites an existing playlist file.

WAV playlists recheck their files against the published PCM digests. Encoded
playlists use the same durable publication records and file validation as CUE
dependencies. The queue stores the planned paths, titles and text options before
encoding begins. Final durations come from the completed encoding requests.
Restarting the queue does not reread current preferences or metadata. A prepared
playlist publication resumes from its journal without re-encoding completed
audio.

`JobResult.playlists` is separate from `cue_sheets`. Extraction manifests and
durable task publication preserve both. Repair publication includes playlists
in its replacement transaction. It updates the repaired durations and does not
present the repair as a new optical read.

## Implementation

- `core/models/playlist.py` owns typed preferences and resolved entries.
- `outputs/playlist.py` serializes a resolved playlist, with no device or codec
  dependencies.
- `encoding/playlist.py` freezes output membership and display metadata.
- `encoding/completion.py` publishes encoded companions through the queue
  journal.
- `outputs/extraction_playlists.py` publishes validated WAV playlists.

The virtual drive uses these same paths. Focused tests cover all extraction
arrangements, retained WAV and multiple presets, processed durations, cancellation,
encoder failure, mutation refusal and process restart. Repair tests cover
CTDB replacement.
