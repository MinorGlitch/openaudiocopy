# Drive speed, spin-up and recovery

Reference checked on 2026-10-29. This covers command requirements, the EAC 1.8
behavior OpenAudioCopy follows, and the schedule OpenAudioCopy uses to slow the
drive while recovering damaged audio. It does not establish physical drive
compatibility.

## Portable interface

Use explicit integer kB/s for device commands and reports. CD audio at 1x is
176,400 bytes/s; the common integer command approximation is 176 kB/s. Do not
use the 150 kB/s filesystem-sector multiplier for raw audio. Requested speed,
reported current speed and measured extraction throughput are different facts.
[libcdio documents and implements that distinction](https://github.com/libcdio/libcdio/blob/master/lib/driver/mmc/mmc_hl_cmds.c#L173-L198).

A successful setter means the command completed. Follow it with a current-speed
query when available. Drives can quantize or ignore requests; neither command
success nor a speed change establishes fresh, independent audio. Reading strategy
and cache handling retain their existing responsibilities.

The standard capabilities page supplies current and maximum read speeds. Those
two numbers are not a complete list of selectable rates. Show requested ceilings
as requests, and do not describe synthesized choices as discovered support.
Capture the previous numeric rate before changing it and attempt to restore that
rate on completion, error and cancellation. This cannot prove restoration of an
unknown previous automatic or CAV policy.

## Native commands

### Linux and shared MMC

The existing SG_IO transport can send MODE SENSE(10), opcode `0x5A`, page `0x2A`,
with DBD set. Parse the actual transferred bytes, the declared response length,
the full big-endian block-descriptor length at bytes 6-7, and the page length.
The page begins after the eight-byte header and any descriptors. Its maximum
read speed is BE16 at page offset 8; current read speed is BE16 at page offset
14. Reject truncated or wrong-page responses. Unknown or zero fields are not
confirmation that speed control works.

SET CD SPEED is a 12-byte CDB, opcode `0xBB`, with the requested read rate in
big-endian bytes 2-3 and write rate `0xFFFF` in bytes 4-5. `0xFFFF` requests the
maximum rate. There is no data payload. EAC and libcdio both send that write-rate
value; libcdio documents a drive that rejects a zero write rate.
[libcdio command implementation](https://github.com/libcdio/libcdio/blob/master/lib/driver/mmc/mmc_ll_cmds.c#L385-L406).

MODE SENSE(6) is an available compatibility fallback if a device rejects the
10-byte form. Its header is four bytes and its descriptor-length field is byte
3. Support for one form does not establish support for the other. Apple and
libcdio both contain mode-sense fallback handling.

### Windows

`IOCTL_CDROM_SET_SPEED` is the ordinary driver API for speed selection. Its
`CDROM_SET_SPEED` input is 12 bytes: 32-bit request kind `CdromSetSpeed = 0`,
16-bit read kB/s, 16-bit write kB/s, and a 32-bit rotation enum. The rotation field
describes writing rotation. The operation has no output buffer or applied-speed
result. [Structure](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddcdrm/ns-ntddcdrm-_cdrom_set_speed),
[IOCTL](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddcdrm/ni-ntddcdrm-ioctl_cdrom_set_speed).

The request is `CTL_CODE(FILE_DEVICE_CD_ROM, 0x18, METHOD_BUFFERED,
FILE_READ_ACCESS)`, or `0x24060`. Speed setting can use the ordinary drive handle.
Read-only capabilities queries can reuse buffered SCSI pass-through, subject to
that path's separate handle permissions. Lack of pass-through permission must
not be confused with a speed setter known to be unsupported.
[Microsoft SDK header](https://github.com/microsoft/win32metadata/blob/main/generation/WinSDK/RecompiledIdlHeaders/shared/ntddcdrm.h).

Do not interpret GET PERFORMANCE write-speed descriptors as an exhaustive list
of supported read rates. Current/max capabilities are enough for this milestone.

### macOS

Apple exposes native speed ioctls with one host-endian `uint16_t` argument:

| Request | Definition | Darwin value |
| --- | --- | --- |
| Get current speed | `_IOR('d', 99, uint16_t)` | `0x40026463` |
| Set requested speed | `_IOW('d', 99, uint16_t)` | `0x80026463` |

The units are kB/s. `kCDSpeedMin` is 176 and `kCDSpeedMax` is `0xFFFF`.
[BSD header](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMediaBSDClient.h),
[media API](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMedia.h),
[constants](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDTypes.h).

The BSD implementation forwards these to the media provider. Apple's lower
`GetMediaAccessSpeed` implementation issues a capabilities MODE SENSE and reads
the current rate; it does not merely return the last requested value. The setter
uses SET CD SPEED and checks command completion. No maximum-rate enumeration is
provided by this ioctl pair, so macOS maximum remains unknown unless separately
measured through a supported query.
[BSD dispatch](https://github.com/apple-oss-distributions/IOCDStorageFamily/blob/main/IOCDMediaBSDClient.cpp),
[SCSI implementation](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/main/IOSCSIMultimediaCommands/IOSCSIMultimediaCommandsDevice.cpp#L1871-L2043).

## EAC behavior and OpenAudioCopy's design

### Speed selection

- EAC reads the current and maximum rates from capabilities page `0x2A` and
  sets speed with SET CD SPEED, read rate in bytes 2-3 and write rate `0xFFFF`.
  OpenAudioCopy sends the same commands and validates every response field as
  described above.
- EAC lists selectable speeds by requesting candidate rates and keeping those
  the drive reports back exactly. Listing speeds this way leaves the drive at
  whatever rate was requested last. OpenAudioCopy uses bounded requests,
  records what the drive reports and restores its configured request
  afterwards; see [applying the policy](#applying-the-policy-to-reported-native-rates).
- After extraction, EAC requests the speed that was in effect before it
  started. OpenAudioCopy restores its configured request, as described below.

### Spin-up

EAC's **Spin up drive before extraction** option is stored with the drive
settings. When it is on, EAC warms the drive up with ordinary audio reads near
the start position before the extraction timer starts, rather than waiting a
fixed time. The data read is discarded, and read failures do not stop the
warm-up.

OpenAudioCopy also warms up with reads, not a fixed wait: a bounded,
cancellable sequence of at most eight ordinary reads within two seconds. This
does not measure spindle stability or confirm cache eviction. Keep its samples
outside extraction, checksum, recovery results and quality counters. Respect
current media and readable audio boundaries, and preserve actual command
failures in diagnostics.

### Recovery slowdown

The baseline schedule below matches the speed changes EAC 1.8 makes during
secure extraction. OpenAudioCopy's adaptive policy is built on it, with the
deliberate differences listed after the rules and in
[drive-speed control](DRIVE_SPEED.md). `current` and `ceiling` are indices into
the ascending list of selectable speeds; `position`, `interval` and `next_ramp`
are CD sector positions or distances. They are not acquisition counts or
milliseconds.

| Event | Transition |
| --- | --- |
| Extraction starts | Query and save the initial speed. Select the highest list index whose rate is no greater than the queried rate. Set `current = ceiling`, `trouble = 0`, `interval = 100`, `next_ramp = extraction_end`. |
| A block's first paired read fails | If not cancelled, set `next_ramp = position + interval` using the old interval, even when no further decrease is allowed. Then apply the decrease rules below. |
| The failed pair can decrease speed | Require `current > 0` and `current > ceiling - 2`. Only when `current == ceiling`, increment `trouble`. On the ninth such event, reset `trouble = 0`, decrease `ceiling` once and reset `interval = 100`. Finally decrease `current` once, add 70 to `interval`, and request the selected rate. |
| A round of rereads still fails | Each round collects up to 16 rereads. If it fails, decrease `current` once if above the same two-level floor. Do not change `trouble`, `interval` or `next_ramp`. |
| Reading reaches the deadline | At the start of the next block, if `position >= next_ramp` and `current < ceiling`, set `next_ramp = position + interval`, increase `current` once, and request that rate. |
| Extraction ends | Request the initially saved speed. |

The two-level floor is effectively `max(0, ceiling - 2)`. One damaged region can
produce the first-read decrease followed by one reread decrease. It cannot keep
decreasing without limit just because more rereads fail. Repeated trouble below
the ceiling does not increment the ceiling counter. After the ninth trouble
event at the ceiling, the first-read decrease lands at the new ceiling; another
failed round can then go one level below that new ceiling.

`trouble` counts cumulative trouble encountered at the ceiling during one
extraction. It is reset only at the start and when it lowers the ceiling.
Successful reads, successful rereads, region changes and speed increases do not
reset it. Likewise, successful reads do not shorten `interval`. The ceiling only
moves downward until the next extraction starts.

Deadline ordering matters. The first failed pair schedules acceleration 100
sectors ahead, then changes the interval to 170. If the first round of rereads
also fails, it lowers another level without extending that deadline. After the
first acceleration, the next step waits 170 further sectors. On the ninth
at-ceiling failure, the deadline still uses the previous interval even though the
new interval becomes 170 after reset and increment.

In the baseline, acceleration counts any forward progress, including audio
settled by rereading. OpenAudioCopy requires sustained clean progress before
accelerating. That is OpenAudioCopy's own safety rule, not EAC behavior.

The baseline assumes each requested rate takes effect. OpenAudioCopy instead
retains requested and observed state separately. Unknown, unchanged or
wrong-direction read-back must not create a fictitious speed transition.

### Applying the policy to reported native rates

Keep adaptive decisions in a small policy object that distinguishes a block
about to be reread, a rereading round that settled no more frames, and clean
source progress. The controller owns commands, read-back and restoration. The
reader owns its rounds and read results. Do not substitute a timer or a rule
such as every fourth command for these events. Use distinct sector progress, so
repeated sectors, read-ahead and rereads do not accelerate the drive.
Reset the clean-progress span on new trouble. Keep the at-ceiling trouble counter
cumulative as in the baseline above.

Increase the future clean interval only after a confirmed speed reduction.
Repeated trouble at the lowest selectable rate must not keep lengthening the
delay. The baseline likewise adds 70 sectors only when a failed pair reduces the
speed. OAC adds that increment once per troubled block after its first
confirmed reduction. Later reductions in the same block keep that same backoff,
as the baseline leaves the interval unchanged on reread-only decreases. Neither
policy changes which audio is delivered through this counter.

Native queries expose current/max rates, not every selectable rate.
OpenAudioCopy requests every whole multiple, in the order and with the limits
given in [drive-speed control](DRIVE_SPEED.md), and also keeps a rate a request
was rounded to once requesting that rate confirms it. Linux's `eject -X` lists
speeds from rounded answers alone, requesting one more than each answer, which
is complete only for drives that round up. OpenAudioCopy performs this
preparation once instead of making a new nominal request on each speed decision.
Its list contains only rates that were directly selected and confirmed. Rounded
probe results supply candidates for a second, direct request; repeated values
become one choice. Reductions and numeric acceleration then select from that
list. After clean reading, acceleration may also reselect the original Automatic
mode when the current ceiling permits it; its measured rate is never sent as a
numeric request. Probe limits, unavailable read-back and changing automatic
rates are recorded without claiming complete enumeration.

MMC SET CD SPEED treats a numeric read-speed field as a minimum requested rate;
`0xffff` selects optimal speed. Consequently upward rounding is not inherently
an ignored request. GET PERFORMANCE type 03 enumerates write-speed descriptors,
not independently selectable read-speed levels. Its nominal read-performance
fields cannot supply the missing read-speed list.
[MMC-6 sections 6.7.3.5 and 6.39.2.3](https://www.13thmonkey.org/documentation/SCSI/mmc6r02g.pdf).

A GET SPEED measurement does not expose the prior requested mode. Apple's
setter stores a requested value internally, but its getter reads the current
rate from MODE SENSE page 2A. Restoring that measured number can replace an
optimal-speed request with a lower numeric request. OpenAudioCopy therefore
restores its configured request, using `None` for the native optimal command,
rather than inferring a previous automatic setting from read-back.
This applies on success, failure and cancellation while the same media remains
owned by the session. A confirmed rate never decides which audio is delivered.
[Apple getter and setter](https://github.com/apple-oss-distributions/IOSCSIArchitectureModelFamily/blob/main/IOSCSIMultimediaCommands/IOSCSIMultimediaCommandsDevice.cpp#L1875).

### Logging

EAC's extraction log has one speed line, the measured `Extraction speed`, in
range, track and index extractions. Its configuration header has no selected
drive-speed, spin-up or recovery-slowdown line. Keep the measured
extraction-speed field and place requested/observed rates and changes in the
machine-readable manifest.

See [native reporting rules](EXTRACTION_LOGS.md).

## Remaining hardware questions

The sources establish command formats and the baseline schedule, not which
physical drives honor a requested rate, how quickly they settle, or whether
slowing a specific disc improves recovery. Apple exposes only current speed
through the chosen ioctl. Restoration can fail on removal or device error. The
configured mode is explicit; we cannot restore an unrelated application's
previous setting. Native rate rounding, changing read-back and the effect of
speed on recovery need physical validation in addition to virtual tests.
