# CD writing UI baseline

The writing window follows EAC 1.8's writing dialogs and commands. This pass
restores the layout workflow and keeps OAC's writer services, background jobs,
cancellation and virtual recorder.

## Reference

- EAC's **CD Layout Editor** has the recorder selector, Graphical CD Layout,
  CD Layout table and Used Files list.
- Its menus route File, Layout and CD-R commands. The text CUE editor is only a
  secondary editor within that window.
- Separate dialogs hold the write options and the running write progress.
  Creating an offset test disc uses a compact progress dialog whose visible
  controls are Done, Est. Remaining and Cancel. Ordinary layout writing uses the
  larger progress dialog with the same write handling. Measuring an offset test
  uses a separate Measure Test Disc dialog. Write completion closes progress.
  Ordinary writing also shows a terminal message, and creating an offset test
  disc shows none. Measurement stays open with inline values or errors and
  changes Cancel to OK.
- One append mode adds stored INDEX 00 + 01 audio. Ordinary track append is
  separate, and a menu command controls generated two-second gaps. New-index
  append continues the last track at a sector boundary.

## Implemented workflow

`ui/writing/window.py` edits one `OpenProject`. The graph and the table both
use `plan_disc`, so selecting a pregap or index identifies the actual writer
boundary. Project edits (deleting selected indices and tracks, moving tracks as
a block, placing dragged tracks) are Qt-free functions in
`core/writing/editing.py`. The CD-Text pack count that the native writer shares
is in `core/writing/cd_text.py`. `ui/writing/layout.py` draws the graph with its
ruler, zoom, play cursor and one-track dragging, and holds the draggable list.
EAC's graph row has play, pause and stop buttons like Copy Range, and two small
unlabelled buttons whose purpose is not known. OAC puts zoom in and zoom out
there. The purpose of EAC's four small buttons beside the layout list is not
known either, and OAC keeps Move up and Move down there. Confirmations and
errors use EAC's wording. `ui/writing/transport.py` connects Play, Pause and
Stop to the application's player through `application/writing/playback.py`,
which streams the layout from its source files and generated silence. The Used
Files list shows the imported files independently of the track rows.
`track.py` edits track metadata and exact sector-aligned index positions.
`dialogs.py` contains CD information, raw CUE text, write options and write
progress. Offset-test creation uses the compact form of that same writer
progress component. The virtual workspace's media controls live in
`virtual.py` and a secondary dialog. They submit the same service jobs as
before.

CUE text and file saving use `application/writing/cue.py`, the production
parser and the existing project mapping. An unsuccessful edit keeps the old
project. Append modes use `application/writing/layout.py`. CUE serialization
refuses layouts that would change audio or boundaries. The native project stays
available for those layouts. See [CD writing](../writing/CD_WRITING.md) for the
exact supported forms.

All file preparation, source checks, media inspection, writing, erasing and
read-back stay on workers. The write options alone cannot start recording.
Running progress shows the measured stage, position and elapsed time. Progress
closes after cleanup. Ordinary writing then shows its completion message, with
full diagnostics behind Show Details. Calibration returns to its main window
with any error. OAC deliberately waits for the recorder to settle before it
presents completion, so no prompt opens while cleanup is pending. Closing
requests cancellation and waits for the recorder operation to settle. While a
real disc is being recorded, Cancel, Escape and closing the window first ask
whether to stop writing, because stopping ruins the disc. EAC's write dialog
asks the same for a non-simulated write. Test writes, preparation, read-back
and erasing stop without the question. Deferred recorder inspection is tied to
the window's lifetime.

## Deliberate limits

OAC's native adapters do not expose EAC's historical buffer-fill or
recorder-rate measurements, so the progress dialog does not invent those
values. Test CD-R Capacity needs a recorder backend that can simulate a write
past the reported capacity. Only libburn on Linux can, so the command is
disabled on Windows and macOS. See [writing backends](../writing/BACKENDS.md).
The writer still supports its existing single-session audio layout and backend
capabilities. This UI pass does not claim additional disc formats or physical
drive coverage.

Validation uses virtual writing and read-back, CUE import/edit/save
round-trips, recorded and generated pregaps, additional indices, marker
removal, cancellation and closing during work. `scripts/render_writing.py` runs
actual virtual writing and calibration jobs in temporary state, captures the
dialogs and checks progress width, wrapped status height and compact geometry.
Run it with
`QT_QPA_PLATFORM=cocoa uv run python scripts/render_writing.py --output /tmp/oac-writing`
to check native macOS windows without displaying them on the desktop. Offscreen
and native macOS captures were inspected. The baseline comes from EAC's dialogs
and behaviour. No live EAC session was newly captured for it.
