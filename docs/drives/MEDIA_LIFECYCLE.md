# Disc changes and tray control

The drive selector refreshes while the window is open. It keeps an empty or
disconnected drive selected so that OAC can load a new insertion. Reconnecting a
device with a new OS identifier updates the list. When it is the only available
drive, OAC selects it. With multiple drives, the user selects the intended one.

The toolbar eject button ejects the selected CD. When the drive is empty, the
button asks the drive to close its tray, if the drive supports that command.
After a failed command the current disc stays available and OAC shows the
failure. Commands run off the UI thread and use the same per-device lock as
reading and playback.

## Responsibilities

- Native adapters implement tray movement and supported locking commands.
- `HardwareService` owns per-device locks across loading, discovery and tray
  movement. Refreshing the same insertion returns the existing drive with its
  discovered indices and user edits. A media-generation check recognizes the
  same insertion without reading its TOC again.
- `application/media.py` returns a loaded disc or a specific device error.
- `ui/media_controller.py` schedules refreshes, updates selection and coordinates
  playback handoff and shutdown. After the selection changes, it ignores results
  from older workers. Removing a CD invalidates its metadata review and main-grid
  results. Dialogs that require an insertion declare its ID when opened. File
  comparison, conversion, library work and completed extraction results stay
  open. Removal stops disc playback; playback of saved files continues.
  A temporary status-check failure keeps edits and blocks metadata Apply until
  OAC confirms the same insertion again.
- `ExtractionTray` holds a supported native lock for all optical passes. Cleanup
  restores speed, releases the lock, and closes the read session on every exit.
  Native connections also release their own lock when closed.

The existing **Lock drive tray during extraction** setting requests this lock.
An unsupported lock produces a notice, and reading continues with the existing
media checks. Other locking failures stop the extraction.

**Eject CD after extraction finished** is opt-in. It runs after all requested
Test/Copy passes complete, no track was skipped, speed restoration succeeds and
the tray lock is released. Suspicious positions in a completed pass do not
prevent it. It checks the original insertion again before eject.
OAC closes the read handle before the tray command. The session keeps the
per-device lock throughout, so a background refresh cannot interrupt this
handoff. File encoding may still be running; tray movement does not affect its
results. Cancellation, a read or output failure, a Test/Copy mismatch, failed
speed restoration or a failed unlock prevents automatic eject. OAC reports an
eject failure and keeps the successful audio.

## Native behavior and limits

Windows uses `IOCTL_STORAGE_EJECTION_CONTROL`, whose locks belong to the open
handle. Windows releases them when the process ends. It uses
`IOCTL_STORAGE_EJECT_MEDIA` and `IOCTL_STORAGE_LOAD_MEDIA` for movement.
On Windows and Linux, OAC confirms the insertion through the media-generation
API before ejecting, so an unreadable TOC does not prevent eject. Adapters
without that optional API keep checking the media snapshot.
[Microsoft lock contract](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddstor/ni-ntddstor-ioctl_storage_ejection_control)

Linux uses `CDROM_LOCKDOOR`, `CDROMEJECT` and `CDROMCLOSETRAY`. Its explicit lock
is device-wide, so OAC must unlock it on every exit. Another application's open
handle can delay the physical unlock. A failed lock command can still set the
kernel's lock flag, so cleanup also attempts an unlock after that failure.
Closing OAC's descriptor does not release locks that other applications own.
[Linux driver](https://github.com/torvalds/linux/blob/master/drivers/cdrom/cdrom.c)

macOS uses DiscRecording's `DRDeviceEjectMedia` and `DRDeviceCloseTray`, bound to
the selected IORegistry device. Eject requests a normal unmount and may fail if
another application prevents it. OAC checks the original media entry again just
before eject. The BSD CD reader has no separate physical tray-lock command, so
OAC reports the lock as unsupported. Its exclusive sessions and per-read media
checks still apply. Slot-loading drives may not support closing.
OAC takes the C ABI from Apple's installed `DRCoreDevice.h` and `IOKitLib.h`.

OAC uses no privileged helper, forced unmount, shell eject command or permission
change. Native calls are subject to their OS driver's latency. Shutdown waits for
worker cleanup and never destroys a running native thread.

## Offline validation

The virtual drive uses these same commands and session locks. Eject removes its
disc, and close reinserts it with a new insertion ID. The virtual-drive dialog
also has removal, reinsertion, disconnect and reconnect controls. Its condition
selector offers tray-busy and unsupported-command scenarios.

`tests/media/` covers extraction success, failure and cancellation, restoration
order, refused commands, unchanged and replaced discs, native command buffers,
cleanup, metadata invalidation, worker handoff and shutdown. Native command tests
use emulated OS calls. Validation on physical drives is still pending.
