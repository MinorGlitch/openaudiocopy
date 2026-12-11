# UI reference and verification

OpenAudioCopy uses EAC 1.8's task flow and control grouping as its baseline.
EAC's dialogs, menus and the work each command starts are the reference for
that baseline. Fonts, window frames and native menu placement follow the host
platform. Icons are original SVG artwork.

The application services perform the work. Views select inputs, show progress
and present results. A view never runs a timed demonstration in place of an
operation. The virtual workspace runs the same services without a physical
drive or internet connection.

## Main window and settings

The main window keeps the drive selector and transport row, album fields,
vertical extraction buttons, track table, cover and disc numbering, playback
position and profile bar. Windows-only plugin interfaces remain outside scope.
Provider selection sits beside the main metadata button, and opening lookup
starts the selected provider automatically.

The track table has EAC's columns in its order: Track, Title, Artist,
Composer, Lyrics, Start, Length, Gap, Size, Compr. Size, Read CRC, Test CRC,
CRC and Pre-Emphasis, then OAC's Copy Status and Peak.

- **Size** is the track's PCM in MB of 1,048,576 bytes, truncated, as EAC
  shows it.
- **Compr. Size** is an estimate from the output settings, as in EAC. It shows
  the track's size at the first enabled output preset's bitrate, never a
  written file's size. MP3 VBR presets use LAME's published average for their
  quality, and a WAV preset shows the PCM size. Lossless presets show no
  estimate, since their size depends on the music.
- **CRC** is "OK" when the Read CRC and Test CRC agree and "#" when they
  differ, as in EAC.
- **Pre-Emphasis** is "Yes" or "No" from the TOC's emphasis flag.
- A click in **Lyrics** opens **Edit track lyrics**. EAC leaves the cell empty,
  and OAC shows the first line of the lyrics. OAC saves lyrics with the disc's
  metadata and writes them to files as `LYRICS` (FLAC, Ogg, Opus), `USLT` (ID3)
  or `©lyr` (ALAC). Command-line encoders receive them as `%lyrics%` and
  `%lyricsfile%`.
- The user can drag tracks to another place in the list, as in EAC. A moved
  track keeps its number, as with Sort and Shuffle. Several highlighted tracks
  move together.
- OAC keeps the window's size and place, and the list's column order and
  widths, between sessions. The user can drag columns into another order, which
  EAC does not allow.
- **F2** edits the highlighted track's title, or the first track's title when
  none is highlighted. EAC always starts at the first track. In a title, artist
  or composer cell, **Return** keeps the edit and opens the same cell on the
  next track, and **Shift+Return** opens it on the previous track.
- The album fields carry EAC's tooltips. **Return** moves through them in EAC's
  order (CD Title, CD Artist, CD Performer, Year, Genre, CD Composer, Comment),
  then to the first track number, Number of CDs and CD Number, and then to the
  track list. **Shift+Return** goes back. CD Artist, CD Performer, CD Composer
  and the list's Artist and Composer cells suggest names as the user types.
  Suggestions match any part of a name and come from this disc first, then from
  the saved discs, ordered by how often each name is used. EAC cuts long titles
  at 127 characters, and OAC keeps them whole.
- The cover's right-click menu has EAC's **Remove Cover Image**, **Save Cover
  Image To File** and **Get New Image From Metadata Provider** after OAC's
  **Load cover from file**. Save writes the image's own bytes and proposes
  EAC's name "folder" with the image's type. Get New lists the Cover Art
  Archive's images for the disc's MusicBrainz releases, fronts first, and shows
  the chosen one. **Use This Cover** replaces the cover, and **Cancel** keeps
  it. EAC clears the cover first and leaves it cleared on Cancel.
- The list's right-click menu is EAC's. It has **Copy Selected Tracks** and
  **Copy & Test Selected Tracks** with their Uncompressed and Compressed
  entries, **Test Selected Tracks**, an **Edit** submenu (Select All, Invert
  Selection, Shuffle and Sort, plus OAC's Rename Track), **CD Player Functions**
  (Play, Pause, Stop, Next Title, Previous Title, which act as the transport
  buttons do) and **Options** with the five option sheets.

Settings keep the original categories and dependent control grouping. Native
output presets, provider accounts and drive detection results use the
application's typed models. The UI marks unsupported actions individually. A
title does not carry unavailable styling just because an earlier milestone was
incomplete. See [Settings](../../src/openaudiocopy/ui/settings/README.md) and
[Setup](../drives/SETUP.md). EAC's beginner mode hides advanced commands,
pages and options, as [Beginner mode](BEGINNER_MODE.md) describes.

The system native and OpenAudioCopy themes support Auto, Light and Dark
appearances. Menus use the macOS global menu bar where appropriate. Independent
file jobs use separate windows. Settings, parameter editors and operations that
share exclusive playback or a current disc use modal views where their workflow
needs them. Closing a window waits for its work to stop or finish publication
before it releases its resources.

## Workflow baseline

The current comparison and corrections are grouped by the work the user
performs:

| Area | Reference and current behavior |
| --- | --- |
| CD authoring and writing | [CD Layout Editor](BASELINE_WRITING.md): graphical layout, tracks/indices, used files, CUE editing, separate write options and progress |
| Recording, CD copying and writer calibration | [Recording and recorder workflows](BASELINE_RECORDING.md): compact primary controls, separate configuration and running states |
| Audio-file tools | [Comparison, conversion, splitting and queue](BASELINE_FILE_TOOLS.md): setup, progress and results shown at the appropriate stage |
| Metadata and library | [Metadata workflows](BASELINE_METADATA.md): release selection, field review and artwork; database browsing and direct tag fields |
| Extraction and verification | [Extraction workflows](BASELINE_EXTRACTION.md): Test/Copy, analysis, range selection and status reports |
| Audio processing | [Editor controls](BASELINE_EDITOR.md): dedicated effect controls and analysis results |

Read-offset configuration presents the drive and the published correction
first. Manual correction and offline lookup are secondary options. Drive
selection keeps feature detection and diagnostic reads under Drive options.
AccurateRip takes results only from EAC and dBpoweramp, so Send AccurateRip
Results explains that and points to CTDB submission, which is implemented.
Online verification and offset lookup are separate features, and both are
implemented.

## Deliberate additions

Following the baseline removes no supported OpenAudioCopy feature and weakens
none of their checks. These additions remain:

- The nonmodal audio editor, waveform/spectrogram views, channel selection,
  transport, vertical volume and level meters, and streaming drawing.
- Multiple output presets, WAV/FLAC/MP3/ALAC/Opus support, reviewed tagging and
  renaming, explicit repair review, and recovery after interruption.
- Provider choice, multi-result metadata review, native library management,
  drive names, and the offline virtual workspace.
- Measured verification and extraction results. A familiar label must not
  imply a successful read, write or match that did not occur.

## Checking the interface

Run the full checks with:

```sh
uv run python scripts/check.py
```

Run the application with an offline album with:

```sh
uv run openaudiocopy --virtual-disc
```

`tests/` runs actual Qt signals, worker completion, cancellation, window
ownership and the virtual services. The area references above record the
relevant EAC dialogs and focused checks. They describe a baseline taken from
EAC's windows and behaviour. Nobody has compared every pixel with a running
Windows copy of EAC.

`scripts/render_ui.py` renders the main window and settings with temporary
preferences. Its older extraction/result captures are presentation previews
and do not show the active engine windows. The corresponding baseline
references record the active workflow captures.

The writing renderer runs real virtual-recorder operations and checks the
progress bar and status geometry, including failures and cancellation:

```sh
QT_QPA_PLATFORM=cocoa uv run python scripts/render_writing.py --output /tmp/oac-writing
```

It uses hidden native macOS windows and temporary recorder/filesystem state.
Use `QT_QPA_PLATFORM=offscreen` on other platforms. Native Windows and Linux
appearance still needs testing on those systems.
