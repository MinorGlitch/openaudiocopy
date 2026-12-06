# Disc-edge reading reference

Research date: 2026-10-28. This note answers the addressing and boundary-policy
questions needed for lead-in/lead-out recovery. It compares OpenAudioCopy with
EAC 1.8's offset detection and Overread setting; no physical drive test was run.

## Offset detection and the Overread setting

- EAC 1.8's **Detect read sample offset correction** reports which disc edges
  the drive can read into, and its Apply button ticks **Overread into Lead-In
  and Lead-Out** when the measured offset needs that edge. OpenAudioCopy's
  detection does the same. Like EAC, it probes the two sides independently: 20
  sectors starting at signed LBA −2, then 5 sectors starting two sectors before
  the lead-out. Each probe's result is kept separately. Apply enables
  overreading for a negative correction when the first probe succeeded, or a
  positive correction when the second succeeded.
- A signed sample correction becomes sector addresses and residual sample
  positions. Logical output position and physical read position are therefore
  distinct: overreading supplies offset-correction samples, rather than
  extending the intended track output. Samples the drive cannot supply are
  counted as missing, not invented.
- Overread uses the ordinary MMC `READ CD` command: opcode `0xBE`, 12 command
  bytes, the low 32 address bits in big-endian CDB bytes 2–5, audio selection
  `0x10` and 2352 bytes per sector. Negative addresses therefore become
  two's-complement LBA fields. The C2 variants use selections `0x12`/`0x14` and
  2646/2648-byte records respectively.
- The setting is permission to read past the audio, not proof that the drive
  can. In OAC it never becomes permission to read data tracks or arbitrary
  inter-session holes.

The detection probe establishes command acceptance at those addresses only.
It does not demonstrate independent, correctly addressed PCM from a real
drive. OAC keeps its explicit missing-sample coverage and checksum definitions.

## Native transport findings

### macOS

The published Apple implementation has a usable route through `DKIOCCDREAD`;
negative byte offsets must **not** simply be converted to `UInt64`.

1. `IOCDMediaBSDClient` forwards the unsigned request offset and writes back the
   actual transferred length. An underrun can be returned as success, so the
   caller must validate that length.
   [BSD ioctl implementation](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMediaBSDClient.cpp#L241-L268)
2. `IOCDMedia::readCD` checks the active/open media and buffer, adds the media
   base, then forwards the request. Unlike ordinary `read`, this path has no
   media-capacity check.
   [CD-specific read path](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMedia.cpp#L319-L368)
3. `IOCDBlockStorageDriver::prepareRequest` derives the sector size from selected
   areas. `executeRequest` divides the byte offset by that size into a `UInt32`
   block number and forwards it. CDDA is 2352 bytes; adding error flags makes it
   2646. The intervening deblock/split stages align and bound transfers, without
   checking the disc's last block.
   [CD driver](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDBlockStorageDriver.cpp#L272-L370),
   [request preparation](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDBlockStorageDriver.cpp#L559-L642),
   [storage transfer stages](https://github.com/apple-oss-distributions/IOStorageFamily/blob/main/IOBlockStorageDriver.cpp)
4. `IOCompactDiscServices::doAsyncReadCD` forwards the 32-bit block unchanged.
   `AsyncReadCD` passes it to the command builder, which checks field width and
   buffer capacity, then serializes it into `READ CD` bytes 2–5. Neither adds a
   capacity clamp.
   [CD services](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/main/IOSCSIMultimediaCommands/IOCompactDiscServices.cpp#L288-L336),
   [device read](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/main/IOSCSIMultimediaCommands/IOSCSIMultimediaCommandsDevice.cpp#L902-L938),
   [command builder](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/main/IOSCSIMultimediaCommands/SCSIMultimediaCommands.cpp#L1067-L1145)

Consequence inferred from that source chain: for a whole-disc device, encode
`(lba & 0xffffffff) * selected_sector_size` in the ioctl offset. The driver's
division then yields the intended 32-bit command address. For example, LBA −1 with PCM uses
`0xffffffff * 2352`; wrapping `−2352` to 64 bits would produce a different sector
after division. Keep transfers on each side of the 32-bit wrap separate. Positive
lead-out addresses use the ordinary multiplication. Actual acceptance remains a
drive/firmware/media question, not an OS-level capability guarantee.

### Windows

The standard `IOCTL_CDROM_RAW_READ` path validates the requested end against
`PartitionLength`; unsigned arithmetic also rejects negative offsets. It cannot
serve as the general overread transport. Use the existing class-device SCSI
pass-through route with a bounded `READ CD` command, retaining adapter alignment,
maximum-transfer, sense, cancellation, media-change and exact-length validation.
[Microsoft CD-ROM validation](https://github.com/microsoft/Windows-driver-samples/blob/win11-22h2/storage/class/cdrom/src/ioctl.c#L677-L739)

Buffered `SCSI_PASS_THROUGH` keeps data at a validated aligned offset relative
to the structure. `DataTransferLength` is updated on underrun and must be checked;
a successful OS call alone does not establish a complete audio transfer.
[Microsoft SCSI_PASS_THROUGH API](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddscsi/ns-ntddscsi-_scsi_pass_through)

The SPT documentation specifies alignment for **DataBufferOffset**, while transfer
length must satisfy the command/device's transfer unit. It does not prescribe
rounding `DataTransferLength` to `AlignmentMask + 1`. For READ CD, request the
exact sector count times the selected record size; align the buffer location
separately. Do not apply `READ_TOC_EX`'s specific length-alignment check to SPT,
or report padding as transferred PCM. The published CD-ROM SPT handler forwards
the request synchronously to the lower driver; it does not apply its RAW_READ
or TOC validators to that request.
[Class-driver pass-through handler](https://github.com/microsoft/Windows-driver-samples/blob/win11-22h2/storage/class/cdrom/src/ioctl.c#L3848-L3933)

Microsoft describes buffered SPT as normally used below 16 KiB, and DIRECT for
larger transfers. This is guidance, not a documented hard 16 KiB ceiling. A
conservative bounded edge implementation can retain buffered SPT and use at
most six audio/C2 sectors per command (six 2648-byte records are 15888 bytes),
further limited by the adapter's maximum bytes and physical pages. A 64-sector
buffered request should not be justified solely by its fitting the structure's
32-bit length. DIRECT is the documented alternative if larger transfers are
needed, but requires an aligned data allocation whose lifetime lasts through
the synchronous native call. Both routes must use the class-device handle with
read/write access and validate the returned transfer length and sense data.
[Buffered SPT guidance](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddscsi/ni-ntddscsi-ioctl_scsi_pass_through),
[DIRECT guidance](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddscsi/ni-ntddscsi-ioctl_scsi_pass_through_direct)

### Linux and other upstreams

The existing `SG_IO` path can issue the same bounded `READ CD` command with its
32-bit LBA. libcdio's MMC builder uses a signed sector input, writes the address
field and issues bounded batches with the chosen sector type, audio/C2 fields
and expected record size. Address serialization is distinct from permission to
read outside OAC's configured readable audio range.
[libcdio MMC read builder](https://github.com/libcdio/libcdio/blob/master/lib/driver/mmc/mmc_ll_cmds.c#L287-L335)

CUERipper's public source explicitly pads when its corrected sample position is
negative or beyond audio length. That shows how to separate padding from the read operation,
but it is not an alternative overreading implementation and does not establish that a drive
cannot supply those samples.
[CUERipper sample read](https://github.com/gchudov/cuetools.net/blob/master/CUETools.Ripper.SCSI/SCSIDrive.cs#L1181-L1216)

## Implementation implications

These are OAC design decisions:

- Enable a bounded edge interval explicitly, separately from ordinary TOC
  audio. Do not widen the disc layout or checksum/output ranges.
- Keep lead-in and lead-out results separate and tied to the current medium and
  command mode. A successful shallow probe cannot establish support for a deeper request.
- Validate address continuity using overlapping program-area audio where possible,
  with fresh observations and the existing secure-reading checks. Silence or
  repeated cached data must not manufacture confidence.
- Distinguish unsupported commands/bounds from transient failure or inconclusive
  read results. Never swallow cancellation, media change or malformed transfers as
  ordinary unavailable-edge padding.
- Preserve the configured missing-sample policy and coverage when an edge remains
  unavailable. Test partial sector correction, asymmetric capabilities, short
  transfers, C2, cache behavior and mixed-mode/multisession exclusions through the
  virtual and emulated-native interfaces.

No physical support claim is made for any drive or operating-system release.
The complete published Apple path supports the addressing inference above;
physical validation remains a separate agreed follow-up.
