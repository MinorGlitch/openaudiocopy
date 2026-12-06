# Settings and automatic workflows

## Inserted discs

On loading a disc, the app checks the local library in a worker. A unique saved
record supplies its metadata and cover; the library holds the CD's information
as it was last shown, since every change is saved to it
([Metadata](METADATA.md#the-library-follows-the-loaded-cd)). Multiple editions open the existing metadata
review; the app does not choose an arbitrary edition.

For an unknown disc, General → On unknown CDs selects automatic lookup or the
CD information editor. Clearing that option leaves the disc ready for manual
editing. Lookup uses the provider selected in the main toolbar and its offline
preference. Provider results still require review before they change metadata.

The action belongs to that insertion. Removal, replacement, closing, manual
metadata review or edits made during the lookup prevent an old result from being
applied. A transient media-status error defers the action. An extraction,
playback or another dialog finishes before an automatic review opens. Repeated
polls of the same insertion do not start another lookup.
Gap/index discovery and drive-configuration changes retain the pending lookup
when the device and insertion IDs are unchanged. Discovered layout details do
not count as metadata edits; the metadata comparison keeps its original TOC.

The virtual workspace uses its own library and closed service transport. To try
the unknown-disc flow, delete its saved album in the virtual library, eject and
close the virtual tray. The provider review works offline. Creating a new virtual
workspace seeds its demonstration album again.

## Extraction

Extraction options now configure a typed read policy captured in the job:

- Skip on a read or synchronization error stops the affected output at the first
  failed read or suspicious block and proceeds to independent outputs.
- The duration limit is the selected audio duration multiplied by the chosen
  number. Each Test or Copy pass has its own limit.
- Cooling pauses occur between device commands after the selected active-reading
  interval. They remain cancellable and do not consume the duration limit.

An image or other output joining several regions cannot be published with a hole.
If its read is stopped, that connected output is skipped as a whole. The saved
results retain the attempted reads and terminal status. These limits do not
change the secure reader's vote, cache handling or rereading rounds.

Saved jobs retain their read policy. Deterministic tests use a simulated clock
and ordinary virtual-drive reads; no test needs to wait several real minutes.

Tools → Create M3U playlist writes a playlist for each complete output set. See
[playlists](PLAYLISTS.md) for filenames, encoding, publication and restart behavior.
The completion beep runs after extraction and output processing settle, including
failed extractions; cancellation and merely reopening results do not beep.

## Writing

Writer settings select leave loaded, eject, or eject and reload after writing and
requested read-back finish. The tray command checks the insertion returned by the
writer, so replacing the disc cannot cause the new disc to be ejected. A tray
failure becomes a warning without changing the write or read-back result.
Simulations and cancelled work do not move the tray. Recorder Features displays
capabilities and speeds reported by the selected adapter. These workflows also
work with the virtual recorder. See [CD writing](CD_WRITING.md).

## Consolidated settings

Output Presets owns codecs, tag/artwork policy and encoder concurrency. Metadata
Provider owns service-specific preferences. The editor owns display and listening
controls; its settings retain the working folder and playback-follow preference.

Removed inactive pages and controls include the old codec/ID3 forms, alternate CD
playback, manual MMC command selection, local freedb folders,
duplicate encoder queues and unused system power actions. Imported choices that
have no supported counterpart are reported explicitly. Old native files remain
readable; these values are not presented as functioning controls. An old unsupported
extraction mode requires an explicit Secure or Burst selection, rather than
silently changing the reading strategy.

Native writer changes have offline macOS tests. Actual recorder and tray behavior
on physical drives, including Windows/Linux execution, still requires hardware
validation.
