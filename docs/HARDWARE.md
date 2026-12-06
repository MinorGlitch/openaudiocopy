# Hardware core

The extraction engine still consumes `AudioDrive` and `ReadSession`. Hardware
access lives in `devices/hardware`; it has no Qt, recovery, checksum or output
dependencies. The macOS, Windows and Linux adapters implement discovery, media
loading and sequential CDDA reads through the same interfaces. Recovery and
verification algorithms contain no platform branches.

## Module ownership

| Module | Owns |
| --- | --- |
| `interfaces.py` | Device listings, media generations, raw audio transfers and backend/connection protocols |
| `service.py` | Platform selection, discovery validation, loading and one lock per device across refreshes |
| `drive.py`, `session.py` | Exclusive app sessions, thread ownership, range/capability checks and media checks before and after reads |
| `toc.py` | Full TOC validation and conversion into native immutable disc geometry |
| `audio.py` | Byte-order conversion and 294-byte C2 pointer normalization |
| `macos/registry.py` | Optical-device identities, raw device names and insertion generations from IORegistry |
| `macos/ioctl.py` | Read-only handles, Darwin request structures, actual transfer lengths and native error mapping |
| `macos/direct.py` | Shared MMC commands over the timed native SCSI transport |
| `macos/insertion.py` | Preserve insertion identity only across a verified owned handoff |
| `native/optical-access` | macOS exclusive access, disk arbitration, native command buffers and cleanup |
| `connection.py` | Shared sequential reader connection and media checks around TOC acquisition |
| `macos/backend.py` | Connect macOS discovery and native calls to the common connection interface |
| `windows/discovery.py` | SetupAPI optical interfaces, PnP identities and device-arrival timestamps |
| `windows/kernel.py`, `windows/abi.py` | Fixed-width Win32 declarations, aligned receive buffers and handle lifetime |
| `windows/native.py` | Class-driver TOC/audio commands, media counters and adapter transfer limits |
| `linux/discovery.py` | Whole optical devices and major/minor numbers from sysfs |
| `linux/native.py` | SG_IO commands, SCSI status/sense, media-event timestamps and disk sequence |
| `linux/limits.py` | Kernel queue limits for transfer sizes and scatter/gather segments |
| `windows/backend.py`, `linux/backend.py` | Discovery availability and connections using the shared protocols |
| `ui/workflows/hardware.py` | Background discovery/loading and user-facing device selection |

`HardwareBackend` has only `discover` and `connect`. A connection exposes its
capabilities, media snapshot, `read_audio` and `close`. It returns observations;
it does not align, reread, vote, apply offsets, detect gaps or verify checksums.
Native APIs are loaded only when their platform adapter is selected.

## Identity, lifetime and errors

Use one `HardwareService` per application. Every loaded view of the same device
shares its lock, including after a discovery refresh. Windows/Linux discovery
briefly opens read-only handles to distinguish empty drives from unavailable
drives; permission or capability errors stay visible per device. Loading opens a
temporary connection, reads and validates the TOC,
checks the snapshot again, then closes the handle. Extraction opens its own
connection on its worker thread. Sessions belong to that thread and reject
concurrent/reentrant reads. Context exit closes handles and releases the lock
even after an error or cancellation. This common lock provides app-level
exclusivity. The macOS audio path additionally obtains native exclusive access.

A media generation identifies an insertion, not a TOC hash. Reinserting the same
disc must change it. macOS uses the IORegistry media entry ID and checks that the
whole-media BSD name still belongs to it. Windows combines the PnP last-arrival
FILETIME with the storage driver's media-change counter: the count alone resets
when a driver restarts. Linux combines its retained CD-ROM media-change timestamp
with the kernel disk sequence. Missing generation facilities are unsupported;
there is no fallback to a TOC hash or a consumable media-changed boolean.
Loaded media IDs combine device and
generation identities; the library's TOC fingerprint remains separate.
The shared session compares generation and TOC before and after each read. A
change invalidates the session and discards the payload, even when the read
itself succeeded. Another disc with the same TOC cannot satisfy the old session.

Errors distinguish busy, no media, disconnected, permission denied, timeout,
unsupported feature, malformed response, out-of-range read and closed session.
Removal within an active session becomes `MEDIA_CHANGED`. Only `READ_FAILED`
and a settled native `TIMEOUT` are failed reads that the secure reader counts and
rereads; configuration and identity failures stop the pass instead of repeating
the same invalid request.

## Geometry and audio

The connection supplies full TOC format 2 with binary MSF values and the exact
transferred length. An adapter whose native API returns BCD must normalize it
before constructing the snapshot. The shared decoder validates session markers,
track numbers/order, control bits, MSF addresses and lead-out. It retains data
tracks in geometry while the UI lists only extractable audio. Each session retains
its own observed A2 lead-out. Four-channel audio is explicitly unsupported.
No track index is fabricated.

A drive refuses the full TOC with Illegal Request (for example sense
05/24/00) when the disc has none. The Linux reader and macOS's direct reader then
ask GET CONFIGURATION for the current profile and READ DISC INFORMATION for the
disc status, and report the disc as not audio: a DVD, a Blu-ray or HD DVD
disc, a blank CD, or a CD without a finished session
(`devices/hardware/mmc_media.py`). The window names it instead of reporting a
failed check, and the tray button still ejects it. Any other refusal stays a
failure. The Windows and macOS system readers use the operating system's TOC
requests and report its error as before.

A hardware TOC has unknown pregaps and higher indices per track.
[Addressed subchannel discovery](DISC_LAYOUT.md) fills those findings independently.
Gap policy requires only boundaries used by the selected output; unknown data
pregaps block the preceding audio track. Caller-supplied virtual geometry declares
its gaps. Native reads cannot cross data, session holes or known audio bounds.
Optional bounded [lead-in/out reads](OVERREADING.md) use the same session
validation, cache handling and PCM pipeline. Actual drive support is probed
for the current request; physical validation remains pending.

Audio becomes signed 16-bit stereo little-endian PCM, 2352 bytes per sector.
Every transfer must have exactly the requested length and format. An advertised
C2 transfer contains 2352 audio bytes followed by 294 pointer bytes per sector;
the decoder maps any flagged audio byte to its four-byte stereo frame. C2
normalization is tested independently of native support. Other wire layouts need
explicit decoding before they can be admitted.

`supports_fresh_reads` defaults to false. A new API call, handle or request
number does not prove a new physical acquisition. An adapter can set a transfer's
`fresh` flag only when drive settings and cache handling establish a fresh read. Only then does the shared
session assign a unique acquisition ID. Unknown-freshness reads have no ID and
cannot vote. Secure planning rejects adapters that cannot establish freshness.
C2 support and cache bypass are separate capabilities and never inferred from a
user's preference settings.

## Native extraction

Choose **EAC → Load Audio CD…**. Discovery and TOC loading use a cancellable Qt
worker. No media handle survives the dialog. Use **Burst**, or configure per-drive
capabilities before selecting **Secure**. **Action → Detect Gaps** supplies the
boundaries needed for the other gap policies. Sample correction, WAV output,
CRCs and online/offline AccurateRip use the shared engine.
The macOS adapter uses a short-lived `/dev/rdiskN` handle for background TOC and
metadata loading. The first audio, raw-subchannel or read-speed operation closes
that handle, claims and normally unmounts the disc, then obtains exclusive SCSI
task access. Speed queries, preparation and restoration use this same transport
before any audio is read. Discovery, identity, media checks and TOC loading remain
nonexclusive.
The portable MMC encoders and decoders supply audio, C2, subchannel, speed and
metadata commands. Completion status, sense data and exact transfer counts remain
mandatory. No drive model or disc title selects a different algorithm.

macOS removes its IOCDMedia object during exclusive access and republishes it
after release. The native owner checks the physical device, readiness, removal
lock and TOC across that handoff. Only a fully confirmed handoff can preserve the
old logical insertion ID. A reset, Unit Attention, removal or unverified release
cannot be hidden by an unchanged TOC. Previously mounted volumes are restored;
mount cleanup errors are reported separately from completed audio reads.
The SCSI transport has its own capability identity, so cached feature results
from the ioctl transport must be detected again before automatic secure reading.

Native transports do not themselves advertise fresh reads, cache bypass or C2.
The shared [cache-reading layer](CACHE_READING.md) directly applies per-drive
cache settings to the reading strategy. [Per-drive detection](DRIVE_DETECTION.md)
and saved results configure hardware secure extraction directly. C2 commands
are available for probing on all three native adapters. Detection reports
whether the pointers are returned; using them is the user's choice. Initial physical macOS checks
are described below; Windows, Linux and broader drive coverage remain unverified.
Tray movement, extraction locking and insertion refresh are described in
[Media lifecycle](MEDIA_LIFECYCLE.md). macOS requests a normal unmount as part of
eject. The adapters do not force unmounts, change permissions or invoke a
privileged helper. Permission errors are returned to the user.

Drive enumeration has a five-second timeout. Reads are capped at 64 sectors. Cancellation
is checked before and after native calls and is passed through session opening.
macOS SCSI tasks request a thirty-second timeout for READ CD, including PCM, C2,
disc-edge and raw subchannel reads. Short control and metadata commands retain a
ten-second timeout. The transport does not add retries; rereading remains in
the shared engine. A transport timeout is not a hard application deadline:
the command, buffer and exclusive owner stay alive until the native task settles.
Cancellation discards its result after settlement. Native calls release Python's
GIL; rereading and cache decisions stay in the shared engine.

The drive dialog also provides **Inspect read behavior**, a bounded background
probe. Timings and repeated-read agreement remain observations and cannot enable
secure extraction.

## Windows boundary

The 64-bit Windows adapter enumerates `GUID_DEVINTERFACE_CDROM` with SetupAPI, so
optical devices need no assigned drive letter. Device paths are used for opening;
PnP instance IDs identify drives. SetupAPI lists and native handles have separate
lifetimes and are released on errors and cancellation. Missing last-arrival
metadata makes a drive unavailable rather than weakening insertion checks.
An interface disappearing from the enumeration snapshot is skipped individually;
it does not invalidate a different drive's active session.

`IOCTL_CDROM_READ_TOC_EX` requests binary full TOC format 2.
`IOCTL_CDROM_RAW_READ` uses **start sector × 2048** for `DiskOffset`, mode `CDDA`,
and expects **count × 2352** output bytes. A short successful transfer is an error.
Before the first audio command, `StorageAdapterProperty` supplies maximum transfer
length, physical-page count and alignment. Requests are split to those limits,
with page-aligned receive buffers. Invalid descriptors are reported explicitly.
The public 64-sector limit bounds memory and cancellation checkpoints; it does
not override smaller adapter limits.

The implementation uses read-only shared handles and synchronous class-driver
requests. Cancellation is checked before and after every native command, including
split reads. It cannot interrupt a stalled driver call; this limitation is the
same kind as the Darwin ioctl limitation. No timed-out operation is abandoned
while its buffers or handle could still be in use by the kernel.

## Linux boundary

The 64-bit Linux adapter finds whole SCSI type-5 devices in `/sys/class/block` and
opens their `/dev` block nodes read-only, nonblocking and without following
symlinks. The open descriptor must have the discovered major/minor device number.
Discovery does not depend on `/dev/cdrom` aliases or mounted filesystems.

Generation checks require `CDROM_TIMED_MEDIA_CHANGE` and `BLKGETDISKSEQ`.
The timed ioctl polls media events and retains the last-change timestamp even
when another application consumes a legacy media-change notification. Systems
or drivers missing either facility return an unsupported-device error.

SG_IO sends MMC READ TOC format 2 and READ CD with CDDA user data, optionally
followed by 294 C2 pointer bytes per sector.
Queue `max_hw_sectors_kb`, `max_segments` and `max_segment_size` bound each
request. Page-aligned buffers and split reads accommodate USB adapters with
smaller limits. TOC acquisition reads its header first, then the declared length.
Missing limits are an unsupported-device error, not a guessed request size. The native
boundary checks host status, driver status, SCSI status, sense and residual length;
a successful ioctl alone is insufficient. Commands request a 15-second kernel
timeout. This is not an application deadline: cancellation waits for the kernel
to return, then discards the result. C2, forced fresh reads and cache bypass are
not inferred from SG_IO success.

Primary interface references:

- [Apple CD media requests and returned lengths](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMediaBSDClient.cpp)
- [Apple CD types and binary MSF format](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDTypes.h)
- [Microsoft CD-ROM raw reads](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddcdrm/ni-ntddcdrm-ioctl_cdrom_raw_read)
- [Microsoft RAW_READ_INFO address units](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddcdrm/ns-ntddcdrm-__raw_read_info)
- [Microsoft storage adapter limits](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddstor/ns-ntddstor-_storage_adapter_descriptor)
- [Microsoft media-change counter](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddstor/ni-ntddstor-ioctl_storage_check_verify)
- [Microsoft SetupAPI interface detail](https://learn.microsoft.com/en-us/windows/win32/api/setupapi/nf-setupapi-setupdigetdeviceinterfacedetailw)
- [Linux CD-ROM ioctl implementation](https://github.com/torvalds/linux/blob/master/drivers/cdrom/cdrom.c)
- [libcdio Windows implementation](https://github.com/libcdio/libcdio/blob/master/lib/driver/MSWindows/win32_ioctl.c)
- [CUERipper Windows transport](https://github.com/gchudov/cuetools.net/blob/master/CUETools.Ripper.SCSI/SCSIDrive.cs)
- [Linux CD-ROM ioctl documentation](https://www.kernel.org/doc/html/latest/userspace-api/ioctl/cdrom.html)

## Validation boundary

`tests/hardware` supplies synthetic TOCs and an injected connection. It exercises
PCM/C2 decoding, media replacement, read limits, cancellation, cleanup, capability
rejection, sequential/secure extraction and background UI selection. It does not
contain recorded CD audio or personal drive data. Windows and Linux fixtures run
below the actual adapter, at the native buffer boundary, and also feed WAV
extraction. They cover short transfers, status errors, cancellation, generation
changes, device reconnection, UTF-16 packing and Windows adapter limits.

`scripts/check_macos_abi.py`, `scripts/check_linux_abi.py` and
`scripts/check_windows_abi.py` compile small programs against native headers and
compare sizes, offsets and ioctl constants with the Python declarations. CI runs
the matching check on each OS; Windows requires an MSVC development environment.
The Windows SDK check has not been run locally on the development Mac.

Physical macOS tests now cover discovery, real TOCs, audio extraction, cache
experiments and speed requests on the development drive. The packaged SCSI owner
has also completed mounted-disc takeover, exact audio transfers, failed reads,
insertion preservation and mount restoration. An initially unmounted audio CD
also remained unmounted after the owned read. These results do not establish
coverage of other drives or USB bridges. Removal races, cancellation during
unmount and Windows/Linux hardware behavior still need physical validation.
Passing fake-transport tests or the ABI check does not establish those results.

Optional [drive-speed control](DRIVE_SPEED.md) uses session-scoped preparation,
slowdown while a block is reread, gradual acceleration and restoration. Native commands do not alter
cache handling or fresh-read status.
