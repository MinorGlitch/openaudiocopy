# macOS optical access

This module owns a macOS optical device while OpenAudioCopy sends synchronous
SCSI commands. It contains no extraction, cache, checksum or recovery policy.
The Python hardware adapter supplies the commands and interprets their results.

`MacOSDrive` initially opens the nonexclusive MMC interface. `acquire()` checks
the original whole-media registry ID, physical device, full TOC, ready status and
reported removal lock. Disk Arbitration claims and normally unmounts that drive;
it never forces an unmount. Exclusive SCSI access then replaces the kernel media
object. The same ready, lock and TOC checks run after takeover.

`command()` returns the unmodified native I/O result, service response, task
status, transfer length, sense bytes and transferred data. The GIL is released.
A command's buffer, task and device remain owned until synchronous completion.
The requested timeout limits the SCSI task; it is **not a guarantee that every
USB driver will return by that deadline**. Cancellation must wait for the active
native command to settle. Unit Attention, missing media, delivery/reset failures
and physical disconnection invalidate insertion continuity.

`close()` serializes with commands, checks the lock and TOC before release, waits
up to ten seconds for the kernel's replacement media object, and checks them
again. Only then can its returned registry ID link to the original insertion.
Previously mounted volumes are restored by relative registry location, public
size/content/whole-media properties and original mount path;
originally unmounted volumes remain unmounted. Mount/eject approval callbacks
apply only to this physical drive during handoff, on a continuously serviced
serial dispatch queue. A pending Disk Arbitration operation retains its own
completion context after a timeout; cleanup cannot free that callback's state.
An unfinished operation prevents insertion bridging and is reported explicitly.
Cleanup never sends ALLOW
MEDIUM REMOVAL or retries away Unit Attention. A mount-restoration failure is
available through `cleanup_error`; it does not replace a successful read result.
Uncertain continuity returns no replacement ID.

Standard `/Volumes` mounts use Disk Arbitration's default mount-path request,
which recreates its managed directory after unmounting. A custom mount path is
reused only if it remains an empty directory. Restoration failures include the
operation, native status and available Disk Arbitration explanation.

The caller must close every owner. The destructor also attempts cleanup without
throwing, but cannot report its result. Methods serialize internally and can be
closed by a different worker once reading has settled. A failed explicit release
disposes the complete MMC/SCSI user client after commands have settled, records
the cleanup failure and refuses insertion bridging. Closing that user client
invokes the kernel's ownership cleanup; Python needs no second cleanup queue.
No signal handlers or global drive state are installed.

## Build and offline checks

Build with `uv build --wheel` in this directory. The package requires macOS,
Python 3.14, the Apple SDK, pybind11 and scikit-build-core. It links only Apple's
CoreFoundation, IOKit and DiskArbitration frameworks.

The pure contract checks do not discover or open drives:

```sh
clang++ -std=c++20 -Wall -Wextra -Wconversion -Werror -Isrc tests/contract.cpp -o /tmp/oac-optical-contract
/tmp/oac-optical-contract
```

They are also available through CMake's `OAC_OPTICAL_TESTS` option. Physical tests
of the packaged owner on the development Mac cover mounted and unmounted audio
CDs, exact reads, failed commands, insertion preservation and mount restoration.
Cancellation during unmount, media-removal races and other drives/USB bridges
still require physical validation.

## Source contracts

- Apple's SDK `IOKit/scsi/SCSITaskLib.h`, `SCSITask.h` and `MMCDeviceInterface.h`
  define exclusive access, synchronous tasks and service/task status meanings.
- [IOSCSIMultimediaCommandsDevice](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/7bfaab14df58ab758e0e1a30da8c603563ee0aa2/IOSCSIMultimediaCommands/IOSCSIMultimediaCommandsDevice.cpp)
  implements MMC exclusive-access transitions and kernel media suspension.
- [IOBlockStorageDriver](https://github.com/apple-oss-distributions/IOStorageFamily/blob/7edb88fbae296fb7c8ce2f64e115e116e566d51c/IOBlockStorageDriver.cpp)
  implements media decommissioning, republishing and removal locking.
- [IOCDPartitionScheme locations](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/b948d139d0f916dbb1a28044870b8613fb845bcc/IOCDPartitionScheme.cpp#L688-L704)
  identify CD partitions in their relative registry paths. `Base` is an internal
  IOMedia field, not a published registry property; no missing value is guessed.
- [MMC user-client disposal](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/7bfaab14df58ab758e0e1a30da8c603563ee0aa2/UserClientLib/MMCDeviceUserClientClass.cpp#L430-L444)
  closes the shared IOKit connection. The kernel's
  [clientClose/HandleTerminate path](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/7bfaab14df58ab758e0e1a30da8c603563ee0aa2/UserClient/SCSITaskUserClient.cpp#L2574-L2618)
  releases exclusive ownership and remaining task resources.
- [Disk Arbitration](https://developer.apple.com/documentation/diskarbitration)
  supplies normal claim, unmount, mount and approval operations. A claim alone
  does not prove that the inserted CD remained the same during takeover.

These guards depend on the drive accurately reporting and honoring its removal
lock. A drive that cannot establish that protection is refused; matching TOCs
alone cannot distinguish two copies of the same disc.
