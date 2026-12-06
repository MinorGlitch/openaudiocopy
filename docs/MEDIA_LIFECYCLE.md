# Disc changes and tray control

The drive selector refreshes while the window is open. It retains an empty or
disconnected selection so a new insertion can be loaded. Reconnecting a device
with a new OS identifier updates the list; when it is the only available drive,
it becomes the selection. With multiple drives, select the intended one.

The toolbar eject button ejects the selected CD. With an empty drive it requests
tray closing, where the drive supports that command. A failed command leaves
the current disc available and displays the failure. Commands run off the UI
thread and use the same per-device lock as reading and playback.

## Responsibilities

- Native adapters implement tray movement and supported locking commands.
- `HardwareService` owns per-device locks across loading, discovery and tray
  movement. Refreshing the same insertion returns the existing drive, preserving
  discovered indices and user edits. The lightweight generation check avoids
  repeatedly reading its TOC.
- `application/media.py` returns a loaded disc or a specific device error.
- `ui/media_controller.py` schedules refreshes, updates selection and coordinates
  playback handoff and shutdown. Old worker results are ignored after selection
  changes. Removing a CD invalidates its metadata review and main-grid results.
  Dialogs that require an insertion declare its ID when opened. File comparison,
  conversion, library work and completed extraction results remain open.
  Removal stops disc playback, not saved-file playback.
  A temporary status-check failure preserves edits and prevents metadata Apply
  until the same insertion is confirmed again.
- `ExtractionTray` holds a supported native lock for all optical passes. Cleanup
  restores speed, releases the lock, and closes the read session on every exit.
  Native connections also release their own lock when closed.

The existing **Lock drive tray during extraction** setting now requests a lock.
An unsupported lock produces a notice and reading continues with the existing
media checks. Other locking failures stop the extraction.

**Eject CD after extraction finished** is opt-in. It runs after all requested
Test/Copy passes complete, no track was skipped, speed restoration succeeds and
the tray lock is released. Suspicious positions in a completed pass do not
prevent it. It checks the original insertion again before eject.
The read handle closes before the tray command, while the session retains the
per-device lock throughout; background refresh cannot interrupt this handoff.
File encoding may still be running; its results remain independent of tray
movement. Cancellation, read/output failure, a Test/Copy mismatch, failed
restoration or failed unlock prevents automatic eject. Eject failure is reported
without discarding successful audio.

## Native behavior and limits

Windows uses `IOCTL_STORAGE_EJECTION_CONTROL`, whose locks belong to the open
handle and are released by Windows on process termination. It uses
`IOCTL_STORAGE_EJECT_MEDIA` and `IOCTL_STORAGE_LOAD_MEDIA` for movement.
Windows and Linux confirm the insertion through their media-generation API
before ejecting; an unreadable TOC does not prevent eject. Adapters without that
optional API retain the checked media-snapshot path.
[Microsoft lock contract](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddstor/ni-ntddstor-ioctl_storage_ejection_control)

Linux uses `CDROM_LOCKDOOR`, `CDROMEJECT` and `CDROMCLOSETRAY`. Its explicit lock
is device-wide, so orderly unlock is essential; another application's open
handle can prevent immediate physical unlocking. A failed lock command can
still set the kernel's lock flag, so cleanup attempts unlock after that failure
too. Closing our descriptor cannot promise release of locks owned by other
applications. [Linux driver](https://github.com/torvalds/linux/blob/master/drivers/cdrom/cdrom.c)

macOS uses DiscRecording's `DRDeviceEjectMedia` and `DRDeviceCloseTray`, bound to
the selected IORegistry device. Eject requests a normal unmount and may fail if
another application prevents it. The original media entry is rechecked just
before eject. The BSD CD reader has no separate physical tray-lock command;
this is reported as unsupported, while OAC's exclusive sessions and per-read
media checks still apply. Slot-loading drives may not support closing.
The C ABI is taken from Apple's installed `DRCoreDevice.h` and `IOKitLib.h`.

No privileged helper, forced unmount, shell eject command or permission change
is used. Native calls remain subject to their OS driver's latency. Shutdown
waits for worker cleanup; it does not destroy a running native thread.

## Offline validation

The virtual drive uses these same commands and session locks. Eject removes its
disc; close reinserts it with a new insertion ID. The virtual-drive dialog also
provides removal, reinsertion, disconnect and reconnect controls. Tray-busy and
unsupported-command scenarios are available in its condition selector.

`tests/media/` covers extraction success/failure/cancellation, restoration order,
refused commands, unchanged/replaced discs, native command buffers, cleanup,
metadata invalidation, worker handoff and shutdown. Native command tests use
emulated OS calls; physical drive validation remains pending.
