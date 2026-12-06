# Settings and automatic workflows

## Inserted discs

On loading a disc, the app checks the local library in a worker. When exactly
one saved record matches, that record supplies the metadata and cover. The app
saves every change to the library, so the library holds the CD's information as
it was last shown. See
[Metadata](../metadata/METADATA.md#the-library-follows-the-loaded-cd). When
several editions match, the app opens the existing metadata review so the user
chooses the edition.

For an unknown disc, General → On unknown CDs selects automatic lookup or the
CD information editor. Clearing that option leaves the disc ready for manual
editing. Lookup uses the provider selected in the main toolbar and its offline
preference. The user still reviews provider results before they change
metadata.

The action belongs to that insertion. Removal, replacement, closing, manual
metadata review or edits made during the lookup stop the app from applying an
old result. A transient media-status error defers the action. An automatic
review waits until any extraction, playback or other dialog finishes. Repeated
polls of the same insertion do not start another lookup. Gap and index
discovery and drive-configuration changes keep the pending lookup while the
device and insertion IDs stay the same. Discovered layout details do not count
as metadata edits. The metadata comparison keeps its original TOC.

The virtual workspace uses its own library and closed service transport. To try
the unknown-disc flow, delete its saved album in the virtual library, eject and
close the virtual tray. The provider review works offline. Creating a new virtual
workspace seeds its demonstration album again.

## Extraction

Extraction options configure a typed read policy that the job captures:

- Skip on a read or synchronization error stops the affected output at the first
  failed read or suspicious block and proceeds to independent outputs.
- The duration limit is the selected audio duration multiplied by the chosen
  number. Each Test or Copy pass has its own limit.
- After the selected active-reading interval, cooling pauses occur between
  device commands. The user can cancel a pause, and pauses do not count toward
  the duration limit.

OAC never publishes an image or other output that joins several regions with a
hole in it. If its read stops, OAC skips that connected output as a whole. The
saved results retain the attempted reads and terminal status. These limits do
not change the secure reader's vote, cache handling or rereading rounds.

Saved jobs retain their read policy. Deterministic tests use a simulated clock
and ordinary virtual-drive reads, so no test waits several real minutes.

Tools → Create M3U playlist writes a playlist for each complete output set.
[Playlists](../output/PLAYLISTS.md) describes filenames, encoding, publication
and restart behavior. The completion beep sounds once extraction and output
processing settle, also after a failed extraction. Cancellation and reopening
results do not beep.

## Writing

Writer settings choose what happens once writing and any requested read-back
finish: leave the disc loaded, eject it, or eject and reload it. The tray
command checks the insertion returned by the writer, so it never ejects a disc
the user put in afterwards. A tray failure becomes a warning and leaves the
write and read-back results unchanged. Simulations and cancelled work do not
move the tray. Recorder Features displays
capabilities and speeds reported by the selected adapter. These workflows also
work with the virtual recorder. See [CD writing](../writing/CD_WRITING.md).

## Consolidated settings

Output Presets owns codecs, tag and artwork policy and encoder concurrency.
Metadata Provider owns service-specific preferences. The editor owns display and
listening controls. Its settings retain the working folder and playback-follow
preference.

The removed inactive pages and controls include the old codec and ID3 forms,
alternate CD playback, manual MMC command selection, local freedb folders,
duplicate encoder queues and unused system power actions. Import reports each
imported choice that has no supported counterpart. Old native files stay
readable, and the UI does not show these values as working controls. An old
unsupported extraction mode requires the user to select Secure or Burst. OAC
does not change the reading strategy on its own.

Native writer changes have offline macOS tests. Actual recorder and tray behavior
on physical drives, including Windows and Linux execution, still requires
hardware validation.
