# CD writing UI baseline

The writing window follows EAC 1.8's writing dialogs and commands. This pass
restores the layout workflow while retaining OAC's writer services, background
jobs, cancellation and virtual recorder.

## Reference

- EAC's **CD Layout Editor** has the recorder selector, Graphical CD Layout,
  CD Layout table and Used Files list.
- Its menus route File, Layout and CD-R commands. The text CUE editor is a
  secondary editor, not the entire authoring window.
- Separate dialogs hold write options and running write progress. Creating an
  offset test disc instead uses a compact progress dialog whose visible controls
  are Done, Est. Remaining and Cancel. Ordinary layout writing uses the larger
  progress dialog with the same write handling. Measuring an offset test uses a
  separate Measure Test Disc dialog.
  Write completion closes progress; ordinary writing also shows a terminal
  message, whereas creating an offset test disc does not. Measurement remains open
  with inline values or errors and changes Cancel to OK.
- One append mode adds stored INDEX 00 + 01 audio. Ordinary track append is
  separate, and a menu command controls generated two-second gaps. New-index
  append continues the last track at a sector boundary.

## Implemented workflow

`ui/writing/window.py` edits one `OpenProject`. The graph and table both use
`plan_disc`, so selecting a pregap or index identifies the actual writer boundary.
Edits to the project (deleting selected indices and tracks, moving tracks as a
block, placing dragged tracks) are Qt-free functions in `core/writing/editing.py`;
the CD-Text pack count shared with the native writer is in
`core/writing/cd_text.py`. `ui/writing/layout.py` draws the graph with its
ruler, zoom, play cursor and one-track dragging, and holds the draggable list.
EAC's graph row has play, pause and stop buttons like Copy Range, and two small
unlabelled buttons whose purpose is not known; OAC puts zoom in and zoom out
there. EAC's four small buttons beside the layout list are not known either;
OAC keeps Move up and Move down. Confirmations and errors use EAC's wording.
`ui/writing/transport.py` connects Play, Pause and Stop to the application's
player through `application/writing/playback.py`, which streams the layout from
its source files and generated silence.
The Used Files list shows the imported files independently of track rows.
`track.py` edits track metadata and exact sector-aligned index positions.
`dialogs.py` contains CD information, raw CUE text, write options and write
progress. Offset-test creation uses the compact form of that same writer
progress component. The virtual workspace's media controls live in `virtual.py`
and a secondary dialog. They submit the same service jobs as before.

CUE text and file saving use `application/writing/cue.py`, the production parser
and the existing project mapping. An unsuccessful edit preserves the old project.
Append modes use `application/writing/layout.py`. CUE serialization refuses
layouts that would change audio or boundaries; the native project remains
available for them. See [CD writing](CD_WRITING.md) for the exact supported forms.

All file preparation, source checks, media inspection, writing, erasing and
read-back remain on workers. Write options alone cannot start recording. Running
progress shows measured stage, position and elapsed time. Progress closes after
cleanup. Ordinary writing then shows its completion message with full diagnostics
behind Show Details; calibration returns to its main window with any error.
OAC deliberately settles the recorder before presenting completion, rather than
opening a prompt while cleanup is pending. Closing requests cancellation and waits
for the recorder operation to settle. While a real disc is being recorded,
Cancel, Escape and closing the window first ask whether to stop writing, as
EAC's write dialog does for a non-simulated write, because stopping ruins the
disc. Test writes, preparation, read-back and erasing are stopped without the
question. Deferred recorder inspection is tied to
the window's lifetime.

## Deliberate limits

OAC's native adapters do not expose EAC's historical buffer-fill or recorder-rate
measurements, so the progress dialog does not invent those values. Test CD-R
Capacity needs a recorder backend that can simulate a write past the reported
capacity; only libburn on Linux can, so the command is disabled on Windows and
macOS (see [writing backends](CD_WRITING_BACKENDS.md)). The writer still supports its existing single-session
audio layout and backend capabilities. This UI pass does not claim additional
disc formats or physical drive coverage.

Validation uses virtual writing and read-back, CUE import/edit/save round-trips,
recorded and generated pregaps, additional indices, marker removal, cancellation
and closing during work. `scripts/render_writing.py` runs actual virtual writing
and calibration jobs in temporary state, captures the dialogs and checks
progress width, wrapped status height and compact geometry. Run it with
`QT_QPA_PLATFORM=cocoa uv run python scripts/render_writing.py --output /tmp/oac-writing`
to check native macOS windows without displaying them on the desktop. Offscreen
and native macOS captures were inspected. The baseline is taken from EAC's
dialogs and behaviour, not a newly captured live EAC session.
