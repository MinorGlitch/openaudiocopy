# Disc-edge reading reference

Research date: 2026-10-28. This note answers the addressing and boundary-policy
questions needed for lead-in and lead-out recovery. It compares OpenAudioCopy
with EAC 1.8's offset detection and Overread setting. No physical drive was
tested.

## Offset detection and the Overread setting

- EAC 1.8's **Detect read sample offset correction** reports which disc edges
  the drive can read into, and its Apply button ticks **Overread into Lead-In
  and Lead-Out** when the measured offset needs that edge. OpenAudioCopy's
  detection does the same. Like EAC, it probes the two sides independently: 20
  sectors starting at signed LBA −2, then 5 sectors starting two sectors before
  the lead-out. Each probe's result is kept separately. Apply enables
  overreading for a negative correction when the first probe succeeded, or a
  positive correction when the second succeeded.
- OAC converts a signed sample correction into sector addresses and residual
  sample positions. The logical output position and the physical read position
  therefore differ. Overreading supplies the samples that offset correction
  needs and leaves the extent of the intended track output unchanged. OAC
  counts samples the drive cannot supply as missing and never invents them.
- Overread uses the ordinary MMC `READ CD` command: opcode `0xBE`, 12 command
  bytes, the address in big-endian CDB bytes 2 to 5, audio selection `0x10` and
  2352 bytes per sector. Positions before zero use `READ CD MSF` (`0xB9`)
  instead, with binary start and end MSF counted from 00:00:00 at LBA −150.
  Drives reject a negative `READ CD` address; a tested USB drive answered
  sense 05/21/00 and read the same sectors by MSF. The C2 variants use
  selections `0x12` and `0x14` with 2646-byte and 2648-byte records
  respectively.
- The setting permits reading past the audio and says nothing about whether the
  drive can. OAC never extends it to data tracks or arbitrary inter-session
  holes.

The detection probe shows only that the drive accepts commands at those
addresses. It does not show that a real drive returns independent, correctly
addressed PCM. OAC keeps its explicit missing-sample coverage and checksum
definitions.

## Native transport findings

### macOS

The published Apple implementation has a usable route through `DKIOCCDREAD`.
Negative byte offsets must **not** simply be converted to `UInt64`.

1. `IOCDMediaBSDClient` forwards the unsigned request offset and writes back the
   actual transferred length. It can return an underrun as success, so the
   caller must validate that length.
   [BSD ioctl implementation](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMediaBSDClient.cpp#L241-L268)
2. `IOCDMedia::readCD` checks the active/open media and buffer, adds the media
   base, then forwards the request. Unlike ordinary `read`, this path has no
   media-capacity check.
   [CD-specific read path](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMedia.cpp#L319-L368)
3. `IOCDBlockStorageDriver::prepareRequest` derives the sector size from selected
   areas. `executeRequest` divides the byte offset by that size into a `UInt32`
   block number and forwards it. CDDA is 2352 bytes; adding error flags makes it
   2646. The deblock and split stages between them align and bound transfers
   but do not check the disc's last block.
   [CD driver](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDBlockStorageDriver.cpp#L272-L370),
   [request preparation](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDBlockStorageDriver.cpp#L559-L642),
   [storage transfer stages](https://github.com/apple-oss-distributions/IOStorageFamily/blob/main/IOBlockStorageDriver.cpp)
4. `IOCompactDiscServices::doAsyncReadCD` forwards the 32-bit block unchanged.
   `AsyncReadCD` passes it to the command builder, which checks field width and
   buffer capacity, then serializes it into `READ CD` bytes 2 to 5. Neither
   adds a capacity clamp.
   [CD services](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/main/IOSCSIMultimediaCommands/IOCompactDiscServices.cpp#L288-L336),
   [device read](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/main/IOSCSIMultimediaCommands/IOSCSIMultimediaCommandsDevice.cpp#L902-L938),
   [command builder](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/main/IOSCSIMultimediaCommands/SCSIMultimediaCommands.cpp#L1067-L1145)

This source chain implies that a whole-disc device needs the ioctl offset
`(lba & 0xffffffff) * selected_sector_size`. The driver's division then yields
the intended 32-bit command address. For example, LBA −1 with PCM uses
`0xffffffff * 2352`. Wrapping `−2352` to 64 bits would produce a different sector
after division. Keep transfers on each side of the 32-bit wrap separate. Positive
lead-out addresses use the ordinary multiplication. Whether a request is accepted
still depends on the drive, firmware and medium; the OS path guarantees nothing
about it.

### Windows

The standard `IOCTL_CDROM_RAW_READ` path validates the requested end against
`PartitionLength`, and its unsigned arithmetic also rejects negative offsets. It
cannot be the general overread transport. Use the existing class-device SCSI
pass-through route with a bounded `READ CD` command, and keep adapter alignment,
maximum-transfer, sense, cancellation, media-change and exact-length validation.
[Microsoft CD-ROM validation](https://github.com/microsoft/Windows-driver-samples/blob/win11-22h2/storage/class/cdrom/src/ioctl.c#L677-L739)

Buffered `SCSI_PASS_THROUGH` keeps data at a validated aligned offset relative
to the structure. Windows updates `DataTransferLength` on underrun, so the caller
must check it. A successful OS call alone does not establish a complete audio
transfer.
[Microsoft SCSI_PASS_THROUGH API](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddscsi/ns-ntddscsi-_scsi_pass_through)

The SPT documentation specifies alignment for **DataBufferOffset**. The transfer
length must satisfy the transfer unit of the command and device. The
documentation does not ask for `DataTransferLength` to be rounded to
`AlignmentMask + 1`. For READ CD, request the exact sector count times the
selected record size, and align the buffer location separately. Do not apply
`READ_TOC_EX`'s specific length-alignment check to SPT, or report padding as
transferred PCM. The published CD-ROM SPT handler forwards the request
synchronously to the lower driver without applying its RAW_READ or TOC
validators to it.
[Class-driver pass-through handler](https://github.com/microsoft/Windows-driver-samples/blob/win11-22h2/storage/class/cdrom/src/ioctl.c#L3848-L3933)

Microsoft describes buffered SPT as normally used below 16 KiB, and DIRECT for
larger transfers. Microsoft gives this as guidance and documents no hard 16 KiB
ceiling. A conservative bounded edge implementation can keep buffered SPT and
send at most six audio/C2 sectors per command. Six 2648-byte records are 15888
bytes. The adapter's maximum bytes and physical pages limit the count further.
That a 64-sector buffered request fits the structure's 32-bit length field does
not by itself justify it. DIRECT is the documented alternative for larger
transfers. It requires an aligned data allocation that lives until the
synchronous native call returns. Both routes must use the class-device handle
with read/write access and validate the returned transfer length and sense data.
[Buffered SPT guidance](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddscsi/ni-ntddscsi-ioctl_scsi_pass_through),
[DIRECT guidance](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddscsi/ni-ntddscsi-ioctl_scsi_pass_through_direct)

### Linux and other upstreams

The existing `SG_IO` path can issue the same bounded `READ CD` command with its
32-bit LBA. libcdio's MMC builder uses a signed sector input, writes the address
field and issues bounded batches with the chosen sector type, audio/C2 fields
and expected record size. Encoding an address grants no permission to read
outside OAC's configured readable audio range.
[libcdio MMC read builder](https://github.com/libcdio/libcdio/blob/master/lib/driver/mmc/mmc_ll_cmds.c#L287-L335)

CUERipper's public source pads when its corrected sample position is negative or
beyond audio length. It shows how to keep padding separate from the read
operation. Its padding is no substitute for overreading, and it does not show
that a drive cannot supply those samples.
[CUERipper sample read](https://github.com/gchudov/cuetools.net/blob/master/CUETools.Ripper.SCSI/SCSIDrive.cs#L1181-L1216)

## Implementation implications

These are OAC design decisions:

- Enable a bounded edge interval explicitly, separately from ordinary TOC
  audio. Do not widen the disc layout or the checksum or output ranges.
- Keep lead-in and lead-out results separate and tied to the current medium and
  command mode. A successful shallow probe cannot establish support for a
  deeper request.
- Validate address continuity using overlapping program-area audio where
  possible, with fresh observations and the existing secure-reading checks.
  Silence or repeated cached data must not count as confirmation.
- Distinguish unsupported commands or bounds from transient failure or
  inconclusive read results. Never turn cancellation, a media change or a
  malformed transfer into ordinary unavailable-edge padding.
- Preserve the configured missing-sample policy and coverage when an edge remains
  unavailable. Test partial sector correction, asymmetric capabilities, short
  transfers, C2, cache behavior and mixed-mode and multisession exclusions
  through the virtual and emulated-native interfaces.

This note makes no physical support claim for any drive or operating-system
release. The complete published Apple path supports the addressing inference
above. Physical validation is a separate, agreed follow-up.
