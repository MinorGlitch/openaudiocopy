# Hardware core

The extraction engine still consumes `AudioDrive` and `ReadSession`. Hardware
access is in `devices/hardware`, which has no Qt, recovery, checksum or output
dependencies. The macOS, Windows and Linux adapters implement discovery, media
loading and sequential CDDA reads through the same interfaces. Recovery and
verification algorithms contain no platform branches.

## Module ownership

| Module | Owns |
| --- | --- |
| `interfaces.py` | Device listings, media generations, raw audio transfers and backend/connection protocols |
| `service.py` | Platform selection, discovery validation, loading and one lock per device across refreshes |
| `drive.py`, `session.py` | Exclusive app sessions, thread ownership, range/capability checks and media checks before and after reads |
| `toc.py` | Where a full TOC transfer ends, TOC validation and conversion into native immutable disc geometry |
| `mmc_audio.py`, `mmc_metadata.py` | MMC audio, C2, CD-Text and identifier requests and the rules for their replies |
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
capabilities, media snapshot, `read_audio` and `close`. It only returns
observations. Alignment, rereading, voting, offsets, gap detection and checksum
verification happen above it. The service loads a platform's native APIs only
when it selects that platform's adapter.

Each platform reader moves bytes to and from its operating system. What the
replies mean is decided once, in shared functions that every reader calls:

- `declared_toc()` ends a full TOC transfer at the length the TOC declares.
- `pointers_from_block_error_data()` reads C2 and block-error sector data.
- `read_cd_text()` takes a refused CD-Text request from a drive that declares
  CD-Text reading as a disc without CD-Text. Every reader passes the command
  channel it uses to ask the drive, or None when it has none.
- `native_identity()` builds a drive identity from its model and firmware.

A fix to one of these rules reaches every platform at once.

## Identity, lifetime and errors

Use one `HardwareService` per application. Every loaded view of the same device
shares its lock, including after a discovery refresh. Windows and Linux
discovery briefly open read-only handles to tell empty drives from unavailable
drives. Permission and capability errors stay visible per device. Loading opens
a temporary connection, reads and validates the TOC, checks the snapshot again,
then closes the handle. Extraction opens its own connection on its worker
thread. Sessions belong to that thread and reject concurrent or reentrant
reads. Context exit closes handles and releases the lock, also after an error
or cancellation. This common lock provides app-level exclusivity. The macOS
audio path also obtains native exclusive access.

A media generation identifies one insertion of a disc, so reinserting the same
disc must change it. macOS uses the IORegistry media entry ID and checks that the
whole-media BSD name still belongs to it. Windows combines the PnP last-arrival
FILETIME with the storage driver's media-change counter. The count alone resets
when a driver restarts. Linux combines its retained CD-ROM media-change timestamp
with the kernel disk sequence. A system or driver without these generation
facilities is unsupported. OAC has no fallback to a TOC hash or a consumable
media-changed boolean. Loaded media IDs combine device and generation
identities. The library's TOC fingerprint is a separate value.
The shared session compares generation and TOC before and after each read. A
change invalidates the session and discards the payload, even when the read
itself succeeded. Another disc with the same TOC cannot satisfy the old session.

Errors distinguish busy, no media, disconnected, permission denied, timeout,
unsupported feature, malformed response, out-of-range read and closed session.
Removal within an active session becomes `MEDIA_CHANGED`. The secure reader
counts and rereads only two errors as failed reads: `READ_FAILED` and a settled
native `TIMEOUT`. Configuration and identity failures stop the pass, so the
reader never repeats the same invalid request.

## Geometry and audio

The connection supplies full TOC format 2 with binary MSF values and the exact
transferred length. An adapter whose native API returns BCD must normalize it
before constructing the snapshot. The shared decoder validates session markers,
track numbers/order, control bits, MSF addresses and lead-out. It retains data
tracks in geometry while the UI lists only extractable audio. Each session
retains its own observed A2 lead-out. Four-channel audio is unsupported. The
decoder never invents a track index.

A drive refuses the full TOC with Illegal Request (for example sense
05/24/00) when the disc has none. The Linux reader and macOS's direct reader then
ask GET CONFIGURATION for the current profile and READ DISC INFORMATION for the
disc status, and report the disc as not audio: a DVD, a Blu-ray or HD DVD
disc, a blank CD, or a CD without a finished session
(`devices/hardware/mmc_media.py`). The window names the kind of disc, and the
tray button still ejects it. Any other refusal stays a failure. The Windows and
macOS system readers use the operating system's TOC requests and report the
operating system's error.

A hardware TOC has unknown pregaps and higher indices per track.
[Addressed subchannel discovery](../extraction/DISC_LAYOUT.md) fills them in
separately. Gap policy requires only the boundaries used by the selected output.
Unknown data pregaps block the preceding audio track. Caller-supplied virtual
geometry declares its gaps. Native reads cannot cross data, session holes or
known audio bounds. Optional bounded
[lead-in/out reads](../drives/OVERREADING.md) use the same session validation,
cache handling and PCM pipeline. OAC probes actual drive support for the current
request. Physical validation remains pending.

`audio.py` converts audio to signed 16-bit stereo little-endian PCM, 2352 bytes
per sector. Every transfer must have exactly the requested length and format. An
advertised C2 transfer contains 2352 audio bytes followed by 294 pointer bytes
per sector. The decoder maps any flagged audio byte to its four-byte stereo
frame. Tests cover C2 normalization independently of native support. Any other
wire layout needs its own explicit decoder before OAC can accept it.

`supports_fresh_reads` defaults to false. A new API call, handle or request
number does not prove a new physical acquisition. An adapter can set a
transfer's `fresh` flag only when drive settings and cache handling establish a
fresh read. Only then does the shared session assign a unique acquisition ID.
Unknown-freshness reads have no ID and cannot vote. Secure planning rejects
adapters that cannot establish freshness. C2 support and cache bypass are
separate capabilities. OAC never infers either from the user's preference
settings.

## Native extraction

Choose **EAC → Load Audio CD…**. Discovery and TOC loading use a cancellable Qt
worker. No media handle stays open after the dialog closes. Use **Burst**, or
configure per-drive capabilities before selecting **Secure**.
**Action → Detect Gaps** supplies the boundaries needed for the other gap
policies. Sample correction, WAV output, CRCs and online and offline
AccurateRip use the shared engine.
The macOS adapter uses a short-lived `/dev/rdiskN` handle for background TOC and
metadata loading. The first audio, raw-subchannel or read-speed operation closes
that handle, claims and normally unmounts the disc, then obtains exclusive SCSI
task access. Speed queries, preparation and restoration use this same transport
before any audio is read. Discovery, identity, media checks and TOC loading remain
nonexclusive.
The portable MMC encoders and decoders supply audio, C2, subchannel, speed and
metadata commands. Completion status, sense data and exact transfer counts remain
mandatory. Every drive model and disc title gets the same algorithm.

macOS removes its IOCDMedia object during exclusive access and republishes it
after release. The native owner checks the physical device, readiness, removal
lock and TOC across that handoff. Only a fully confirmed handoff can preserve the
old logical insertion ID. An unchanged TOC never hides a reset, Unit Attention,
removal or unverified release. The owner remounts volumes that were mounted
before and reports mount cleanup errors separately from completed audio reads.
The SCSI transport has its own capability identity. Features cached for the
ioctl transport must be detected again before automatic secure reading.

Native transports do not themselves advertise fresh reads, cache bypass or C2.
The shared [cache-reading layer](../drives/CACHE_READING.md) applies per-drive
cache settings directly to the reading strategy.
[Per-drive detection](../drives/DETECTION.md) and saved results configure
hardware secure extraction directly. All three native adapters can send C2
commands for probing. Detection reports whether the drive returns the pointers.
The user chooses whether to use them. The validation section below describes
the first physical macOS checks. Windows, Linux and broader drive coverage
remain unverified. [Media lifecycle](../drives/MEDIA_LIFECYCLE.md) describes
tray movement, extraction locking and insertion refresh. macOS requests a normal
unmount as part of eject. The adapters do not force unmounts or change
permissions, and only Linux's vendor read commands use a privileged helper. They
return permission errors to the user.

Drive enumeration has a five-second timeout. A read covers at most 64 sectors.
The adapters check cancellation before and after native calls and pass it
through session opening. macOS SCSI tasks request a thirty-second timeout for
audio reads with any read command, including PCM, C2, disc-edge and raw
subchannel reads. Short control and metadata commands keep a ten-second
timeout. The transport adds no retries.
A transport timeout is not a hard application deadline. The command, buffer and
exclusive owner stay alive until the native task settles, and cancellation then
discards its result. Native calls release Python's GIL. Rereading and cache
decisions stay in the shared engine.

Each drive has a read command, chosen in Drive Options or detected. What each
path can send:

| Path | Read commands |
| --- | --- |
| Linux SG_IO | All. Vendor commands go through a small root helper, because the kernel refuses them from ordinary users. Density reopens the drive for writing to change the block mode. |
| Windows | MMC 1 through the class driver's raw read; every other command through the SCSI pass-through handle, including Density's mode change and vendor commands. |
| macOS SCSI task | All except Density, which needs data sent to the drive that this path cannot carry. |
| macOS DKIOCCDREAD | MMC 1 to 4, which the kernel builds as READ CD. Nothing else. |

Density puts back the drive's former block mode when the command changes and
when the session closes. A path that cannot send a command refuses it as
unsupported rather than reading another way.

The drive dialog also provides **Inspect read behavior**, a bounded background
probe. Its timings and repeated-read agreement are observations only and cannot
enable secure extraction.

## Windows boundary

The 64-bit Windows adapter enumerates `GUID_DEVINTERFACE_CDROM` with SetupAPI, so
optical devices need no assigned drive letter. The adapter opens a device by
its path and identifies a drive by its PnP instance ID. SetupAPI lists and
native handles have separate lifetimes. The adapter releases both on errors and
cancellation. A drive without last-arrival metadata is reported unavailable, and
the insertion check stays complete. The adapter skips an interface that
disappears from the enumeration snapshot. Other drives' active sessions stay
valid.

`IOCTL_CDROM_READ_TOC_EX` requests binary full TOC format 2. The class driver
can report padding after the TOC as transferred, 513 bytes for a 224-byte TOC on
the recorded drive, so the TOC ends where its length field says.
`IOCTL_STORAGE_CHECK_VERIFY` returns the media-change count. The class driver
answers `IOCTL_STORAGE_CHECK_VERIFY2` without it. With mode `RawWithC2` the
class driver asks the drive for C2 and block-error data. Each sector's audio is
followed by the 294 pointer bytes, a block-error byte and a pad byte whose value
the drive chooses. The class driver reports a refused CD-Text request as Windows
error 1, so the adapter asks the drive through SCSI pass-through whether it
reads CD-Text. Some USB enclosures report the model in the vendor field and leave
the product blank.
`IOCTL_CDROM_RAW_READ` uses **start sector × 2048** for `DiskOffset`, mode `CDDA`,
and expects **count × 2352** output bytes. A short successful transfer is an
error. Before the first audio command, `StorageAdapterProperty` supplies the
maximum transfer length, physical-page count and alignment. The adapter splits
requests to those limits and uses page-aligned receive buffers. It reports
invalid descriptors as errors. The public 64-sector limit bounds memory and the
spacing of cancellation checks. A smaller adapter limit still applies.

A failed class-driver request returns a Windows error in place of the drive's
sense data. The class driver chooses that error from the sense key, so the
adapter reads it as Linux reads the sense. A medium error arrives as Windows
error 23 whatever its additional sense code, and counts as an unrecovered read
of the failed command. The class driver does not tell deferred errors apart.
An illegal request arrives as error 1, or as error 27 for an address out of
range, and both mean the drive does not support the request. Commands sent
through SCSI pass-through return the sense data itself.

The implementation uses read-only shared handles and synchronous class-driver
requests. The adapter checks cancellation before and after every native command,
including each part of a split read. It cannot interrupt a stalled driver call.
The Darwin ioctl path has the same limitation. The adapter keeps a timed-out
operation's buffers and handle alive while the kernel could still use them.

## Linux boundary

The 64-bit Linux adapter finds whole SCSI type-5 devices in `/sys/class/block` and
opens their `/dev` block nodes read-only, nonblocking and without following
symlinks. The open descriptor must have the discovered major/minor device number.
Discovery does not depend on `/dev/cdrom` aliases or mounted filesystems.

Generation checks require `CDROM_TIMED_MEDIA_CHANGE` and `BLKGETDISKSEQ`.
The timed ioctl polls media events and retains the last-change timestamp even
when another application consumes a legacy media-change notification. On a
system or driver without either facility, the adapter returns an
unsupported-device error.

SG_IO sends MMC READ TOC format 2 and READ CD with CDDA user data, optionally
followed by 294 C2 pointer bytes per sector.
Queue `max_hw_sectors_kb`, `max_segments` and `max_segment_size` bound each
request. Page-aligned buffers and split reads accommodate USB adapters with
smaller limits. TOC acquisition reads its header first, then the declared length.
A missing limit is an unsupported-device error; the adapter never guesses a
request size. The native layer checks host status, driver status, SCSI status,
sense and residual length, because a successful ioctl alone is not enough.
Commands request a 15-second kernel timeout. That timeout is not an application
deadline. Cancellation waits for the kernel to return and then discards the
result. The adapter does not infer C2, forced fresh reads or cache bypass from
SG_IO success.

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

`tests/fixtures/drives` holds recordings of what an operating system and a real
drive returned to each of a reader's requests. `tests/support/recordings.py`
replays them beneath the real reader, so a reader that sends another request or
misreads a reply fails against recorded hardware behavior. The shared fakes
follow the same recordings. `tests/hardware/test_reply_rules.py` tests the shared
reply rules with recorded bytes, and `tests/hardware/test_reader_conformance.py`
gives the same recorded drive replies to every reader that can send MMC commands.
The same drive and disc are recorded on Windows and on Linux, and a failed audio
read must mean the same to both readers. Recordings keep no audio and no serial
numbers.

`scripts/check_macos_abi.py`, `scripts/check_linux_abi.py` and
`scripts/check_windows_abi.py` compile small programs against native headers and
compare sizes, offsets and ioctl constants with the Python declarations. CI runs
the matching check on each OS; Windows requires an MSVC development environment.
The Windows SDK check has not been run locally on the development Mac.

Physical macOS tests now cover discovery, real TOCs, audio extraction, cache
experiments and speed requests on the development drive. The packaged SCSI owner
has also completed mounted-disc takeover, exact audio transfers, failed reads,
insertion preservation and mount restoration. An audio CD that was unmounted
before the owned read stayed unmounted after it. These results do not extend to
other drives or USB bridges. Removal races,
cancellation during unmount and Linux hardware behavior still need physical
validation. The Windows adapter has run on one USB drive in a virtual machine
with the drive passed through, which is where its recording comes from. Fake-transport tests and the ABI check cannot replace that
validation.

Optional [drive-speed control](../drives/SPEED.md) uses session-scoped
preparation, slows down while a block is reread, then accelerates gradually and
restores the speed. Native commands do not alter cache handling or fresh-read
status.
