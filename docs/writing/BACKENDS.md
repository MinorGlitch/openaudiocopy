# CD writing backend investigation

Research date: 2026-10-30. This page records the investigation that preceded
implementation. The approved native design is now implemented; see [CD
writing](CD_WRITING.md) for behavior and validation limits. No physical disc was
written. Context7 was unavailable; the investigation used upstream source,
Microsoft documentation, the installed Apple SDK, and EAC 1.8's behaviour.

## Recommendation

Following review of the cdrdao integration costs, prefer native backends behind
one OAC writer interface: Apple DiscRecording on macOS, IMAPI2 RawCD on Windows,
and libburn on Linux. This design was approved for implementation.
It gives up one shared external executable in exchange for explicit device
ownership and cancellation APIs.

Keep disc authoring, audio preparation and read-back comparison in OAC. Keep
backend code in a native helper with the same structured request/event protocol
on each platform. Native callbacks consume prepared PCM files; they do not call
Python or Qt for audio. Do not add write commands to the existing read session.
Blank media does not have the readable TOC that `HardwareDrive` requires.

This costs more initial implementation and platform testing than a cdrdao
adapter. Windows is the largest task. The IMAPI image creator does not expose
all the layout controls OAC needs, so advanced layouts require a separately
tested raw CD-image renderer. That renderer is substantial format work in its
own right. It belongs in one isolated component, independent of OS device
control.

cdrdao remains a useful authoring/reference implementation. Its TOC supports the
required conventional audio layouts, and EAC has a cdrdao writing path. It is not
the runtime dependency. No cdrdao fork or upstream PR has been created.
Exact negative-prefix writing remains unproven for the
native alternatives and is not a claimed benefit of changing this recommendation.

## Alternatives and platform findings

| Backend | Findings | Decision |
| --- | --- | --- |
| cdrdao on macOS | Native IOKit/SCSITask transport acquires exclusive access. Mounted volumes must be unmounted. IORegistry device paths avoid drive-order selection. | Useful alternative/reference. |
| cdrdao on Linux | Native SG transport opens the device read/write with `O_EXCL`; an access-denied fallback is read-only and must not be treated as writing permission. | Useful alternative/reference. |
| cdrdao on Windows | Current native SPTI transport opens a shared handle. Release source has no active exclusive-access acquisition. Published Windows binaries include MSYS runtime DLLs. | Would require writer-side locking and cancellation work; not selected. |
| Apple DiscRecording | Current macOS SDK includes audio pregap callbacks, additional indices, CD-Text, MCN/ISRC, flags and cancellation. An arm64 probe compiled and linked without touching hardware. | Proposed macOS backend, with exact-layout requirements explicitly enabled. |
| Windows IMAPI2 RawCD | Native COM, with no .NET requirement. Supplies DAO-96 writing, exclusivity, speed selection and cancellation. Its supplied image creator does not expose general authoring setters for arbitrary track indices and pregaps. | Proposed Windows backend; advanced layouts require additional raw-image/subchannel construction. |
| libburn on Linux | C API supports audio SAO, indices, pregaps, text/identifiers, ownership and cancellation. Its documented real-device platforms do not provide an ordinary Windows/macOS solution. | Proposed Linux backend, using its API directly. |

Holding an IMAPI exclusive lock in OAC while starting an unchanged cdrdao child
does not solve Windows ownership. Microsoft's CD-ROM driver associates ownership
with a file object and rejects SCSI commands from other file objects. The child
must acquire access on its own handle, or explicitly support a transferred handle.

During writing, cdrdao ignores SIGINT and handles SIGTERM/SIGQUIT as termination
requests. OAC must not present Windows process termination as graceful burn
cancellation. The integration needs a supported route to that termination handler,
followed by completion and cleanup reporting.

## Layout limits and defaults

Changing APIs does not establish identical layout support across platforms.
Backend checks must verify that the prepared project is representable before
any write begins. The design does not move audio or track boundaries
automatically.

- cdrdao's generic MMC writer emits 150 zero sectors before the first session's
  ordinary data. A follow-up check of 1.2.6 `GenericMMCraw::startDao()` found the
  same fixed 150-sector silence after its lead-in, so choosing raw mode alone
  does not solve this. Conventional first-track hidden audio can follow that
  prefix. Exact reproduction of non-silent audio in physical LBAs -150 through
  -1 would require an explicit backend extension and drive validation. Reject
  an unrepresentable exact-copy layout before writing; do not silently replace
  its audio. Moving the audio into a longer first-track pregap would change the
  layout and still not reproduce it exactly, so the proposal leaves that
  workaround out.
- CD-Text has encoding and drive constraints. Validate conversion and capability
  before burning, and report unrepresentable text; never drop it silently.
- EAC's cdrdao command always allows overburn. OAC writes past the nominal
  capacity only after EAC's questions, and only where the backend can.
  libburn 1.5.6 and later write past the announced size in forced
  session-at-once mode, for a real write as for Test CD-R Capacity's
  simulation. IMAPI2 cannot simulate a write and DiscRecording burns only
  within the size it reports; on Windows and macOS OAC's raw writer does both
  (see "Overburn on every platform" below).
- libburn pads a session-at-once track shorter than four seconds with silence
  to 300 sectors, so the Linux backend reports that it cannot write short
  tracks as they are. Windows and macOS do not report it either way.
- For Quick Erase CD-RW, libburn's fast blank, IMAPI2 with full erase off, and
  DiscRecording's quick erase type all blank only the table of contents.
- For Display CD-R Information, libburn reports the disc status, recorded sectors,
  disc type and the ATIP lead-in. On Windows the drive's disc information gives
  status and disc type, and a READ TOC/PMA/ATIP command the lead-in. macOS
  DiscRecording gives status and used space but no lead-in. The application
  names the manufacturer from the lead-in with one table on every platform.
  Other fields show as unknown.
- A request for simulated writing must fail if unsupported. Apple DiscRecording's
  documented testing flag can otherwise fall back to a real burn. Its pregap and
  SAO properties also need their required flags to prevent silent substitutions.
- libburn's `burn_drive_set_speed_exact` sends SET STREAMING with the Exact bit
  and reports failure when the drive returns sense, even though libburn then
  falls back to SET CD SPEED. Passing −1 for reading asks for the minimum read
  speed. OAC uses plain `burn_drive_set_speed` with reading at maximum, as
  cdrskin does, and treats a refusal as a warning.
- libburn queues its messages and prints none unless asked. It queues each
  refused SCSI command at DEBUG severity with its sense data. The helper drains
  the queue during and after a write or erase.
- A drive reports session-at-once support and R-W subchannel recording in its
  CD Mastering feature (002Eh). Nothing reports MCN or ISRC writing. libburn's
  `sao_block_types` does not come from the drive. Since 0.7.6, libburn sets it
  for every burner without probing. OAC leaves a capability the drive does not
  report undetermined and does not assume it.
- libburn's silent-pregap API explicitly generates zeros; recorded pregap audio
  uses its source/index definitions. Its default first-track gap does not prove
  arbitrary negative-prefix audio support. Nor does IMAPI's special-pregap API
  prove exact negative-LBA placement without validation.
- Reading and writing offsets are different drive properties. Read-back should
  report residual shifts and unavailable edge coverage explicitly. Finding a
  matching overlap does not prove that every requested sample was written.

## EAC 1.8's writing behaviour

EAC 1.8 behaves as follows:

- EAC's write offset moves the audio by whole stereo samples. A positive value
  delays the audio, as OAC's shift does. EAC refuses and reports nothing, and
  samples moved past either end fall off silently. OAC drops the same samples
  and says so.
- Cancelling a real write asks for confirmation. OAC asks the same question.
- When writing through cdrdao, EAC leaves the first 150 sectors out of the
  audio it pipes to cdrdao, because the drive writes the mandatory pregap. EAC
  always passes `--overburn` and ends the stream with 20 sectors of zeros.
  OAC's libburn backend likewise leaves the −150 to −1 prefix to the recorder.
- Its cdrdao TOC files give `START` relative to the track start when a track has
  INDEX 00, and `FILE "-" 0 <duration>` from track start to next track start.
- EAC declares its CD-Text with `LANGUAGE_MAP { 0: 9 }`, which makes block zero
  English. libburn writes that code by default, and OAC's Windows raw image now
  does too.

## Unverified macOS behaviour

These three points come from memory of Apple's DiscRecording headers. They were
not checked against the SDK, and `macos.cpp` is unchanged. Check each against
`DRCoreStatus.h` and `DRCoreTrack.h` before the first macOS burn.

1. **Indeterminate progress.** `kDRStatusPercentCompleteKey` may be −1 while
   DiscRecording cannot measure progress. `macos.cpp` multiplies it by 10000 and
   reports the negative count. The Python protocol used to treat a negative
   count as a failure and cancel the burn. It now reports such a stage as
   indeterminate, so this can no longer stop a recorder, whatever the header
   says. The helper itself still emits the negative number.
2. **ISRC encoding.** `macos.cpp` passes `kDRTrackISRCKey` the twelve ASCII
   characters. The key may require exactly nine bytes in the Q-subchannel form
   (five packed characters, then BCD year and serial). If so, a disc with an
   ISRC fails to burn or records a wrong code.
3. **Copy-prohibited tracks.** `macos.cpp` maps a track without the
   copy-permitted flag to `kDRSCMSCopyrightProtectedCopy`. That state may mean a
   first-generation SCMS copy, recorded with an alternating copy bit, where
   `kDRSCMSCopyrightProtectedOriginal` is the plain copy-prohibited track that
   OAC's model describes.

## Proposed OAC structure

1. A portable disc project stores ordered source ranges, track starts, recorded
   or silent pregaps, indices, metadata and flags. Imported CUE data maps into
   this model before any backend sees it.
2. Preparation uses the existing decoders and processing pipeline to produce
   checked CD-format PCM and a sector-aligned write plan. Finish preparation
   before burning. Explicitly account for final-sector padding; a read failure
   must not become invented silence.
3. A writer service owns media inspection, capability checks, progress,
   cancellation, finalization and release. Extend the existing per-device
   ownership mechanism so polling, playback, extraction and writing cannot open
   competing sessions. This app-level coordination adds to OS ownership.
4. Native adapters translate the prepared plan into the platform's write input.
   A packaged helper contains the platform code and exposes structured progress,
   cancellation and terminal results through the same protocol. It owns the
   native device handle through finalization. Tests cover the raw-image
   generation Windows needs separately from COM and device access. This
   architecture needs no user-selectable cdrdao executables.
5. Read-back releases the writer and reopens through the existing reading stack.
   Compare expected layout and PCM, and report write completion separately from
   successful verification. Verify subchannel metadata where the drive supports
   reading it, and report the other checks as unavailable.
6. A virtual recorder implements the same writer interface. It accepts the same
   prepared plan and exposes its recorded result to the existing virtual reader.
   Scenarios cover capacity, unsupported layouts, cancellation, interrupted
   finalization, writer offsets and read-back faults without internet or hardware.

The initial scope was single-session audio CD-R/CD-RW authoring and writing,
with deliberate CD-RW erasure. Overburn and audio sessions on a disc left open
have since been added (see below); mixed-mode and data authoring remain
separate extensions.

## Session writing (2026-12-03)

`native/disc-writer` now has one platform-independent layer for writing a
session exactly:

- `raw_image.cpp` renders a session from its lead-in to the end of its
  lead-out: the lead-in TOC (track points, A0 to A2, and B0/C0 when the disc is
  left open), CD-Text packs numbered from the session's first track, the
  program area's Q positions, MCN/ISRC frames and the lead-out.
- `mmc.cpp` builds the MMC commands and parses READ DISC INFORMATION, the
  ATIP, GET CONFIGURATION's CD Mastering feature and sense data, behind a
  `Transport` interface.
- `raw_writer.cpp` writes a session in raw mode (write type 3, data block type
  3). It checks the disc's next session, sets the Write Parameters page
  (multi-session 11b when left open), holds the tray, writes from the lead-in
  to the end of the lead-out, repeating a WRITE while the drive reports a long
  write in progress, and waits for SYNCHRONIZE CACHE to settle.
- Transports: `linux_scsi.cpp` (SG_IO on the `/dev/sr` node, opened with
  `O_EXCL`) and `macos_scsi.cpp` (the exclusive SCSI task interface).
  Windows keeps IMAPI2's raw writer, which takes the same rendered image and,
  for a later session, the lead-in `StartOfNextSession` names.

libburn (`libburn.cpp`) and DiscRecording remain the writers of an ordinary
first session, and libburn still discovers drives, erases and tests capacity.
`tests/mmc_contract.cpp` and `tests/raw_writer_contract.cpp` check the
parsers and the raw writer's commands against a simulated blank disc without a
drive.

## Overburn on every platform (2026-12-05)

Each platform's own writer stays the default; OAC's raw writer takes what it
cannot do. The raw writer renders the whole session, so nothing in it stops
at the disc's nominal size. The ATIP's last lead-out only fills the B0 pointer
of a disc left open, and a CD written past its capacity is never left open.

- **Overburn:** macOS and Windows route a project past the capacity to the raw
  writer. Linux keeps libburn's forced session-at-once write.
- **Test CD-R Capacity:** `test_capacity_raw` sets the Write Parameters page's
  test-write bit and writes a silent first session as long as requested (95
  minutes), without a prepared audio file. The first WRITE the drive refuses
  marks the disc's end, and the test reports the sectors before it as reached.
  Linux keeps libburn's simulation.
- **Test writes:** IMAPI2 cannot simulate, and DiscRecording's testing flag
  does not promise to keep the laser off, so both platforms test-write through
  the raw writer when the drive reports raw and test writing.
- **Windows transport:** OAC sends its commands through IMAPI's
  `IDiscRecorder2Ex` command methods while IMAPI holds the recorder
  exclusively; OAC has no SCSI pass-through of its own. A drive's refusal
  arrives as `S_IMAPI_COMMAND_HAS_SENSE_DATA`, a success code with sense data,
  which OAC turns into the same refusal the other transports report.

Whether a drive accepts writes past its nominal capacity is the drive's
choice; the capacity test is how a user finds out, as in EAC. Neither the
Windows nor the macOS route has been run on a real recorder yet.

## Validation still required

The source investigation establishes API and format options; it does not show
that any hardware works. The implementation needs offline TOC/PCM comparisons,
child-process failure and cancellation tests, platform build checks, and the
ordinary virtual workspace workflows. cdrdao's `show-toc`, `show-data` and `read-test` allow useful
reference input checks without a recorder; they do not validate the chosen native
backends. Two independent verifiers should review the
implementation. Physical writing and read-back on actual drives remain deferred,
including USB bridge behavior and permissions in the packaged application.

## Sources

- [cdrdao 1.2.6 release](https://github.com/cdrdao/cdrdao/releases/tag/rel_1_2_6),
  release commit `f00afb2`.
- [cdrdao TOC and commands](https://github.com/cdrdao/cdrdao/blob/rel_1_2_6/dao/cdrdao.man).
- [Darwin transport](https://github.com/cdrdao/cdrdao/blob/rel_1_2_6/dao/ScsiIf-osx.cc),
  [Linux transport](https://github.com/cdrdao/cdrdao/blob/rel_1_2_6/dao/ScsiIf-linux.cc),
  [Windows transport](https://github.com/cdrdao/cdrdao/blob/rel_1_2_6/dao/ScsiIf-nt.cc).
- [Writer cancellation](https://github.com/cdrdao/cdrdao/blob/rel_1_2_6/dao/dao.cc),
  [progress messages](https://github.com/cdrdao/cdrdao/blob/rel_1_2_6/dao/CdrDriver.cc),
  [generic MMC writer](https://github.com/cdrdao/cdrdao/blob/rel_1_2_6/dao/GenericMMC.cc),
  [raw MMC prefix writing](https://github.com/cdrdao/cdrdao/blob/rel_1_2_6/dao/GenericMMCraw.cc#L495).
- [Microsoft RawCD interface](https://learn.microsoft.com/en-us/windows/win32/api/imapi2/nn-imapi2-idiscformat2rawcd),
  [raw image creator](https://learn.microsoft.com/en-us/windows/win32/api/imapi2/nn-imapi2-irawcdimagecreator),
  [CD-ROM driver ownership checks](https://github.com/microsoft/Windows-driver-samples/blob/win11-22h2/storage/class/cdrom/src/cdrom.c).
- [IMAPI disc information](https://learn.microsoft.com/en-us/windows/win32/api/imapi2/nf-imapi2-idiscrecorder2ex-getdiscinformation),
  [protected tray locks](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntddstor/ni-ntddstor-ioctl_storage_ejection_control),
  [exclusive access and explicit dismounting](https://learn.microsoft.com/en-us/windows/win32/api/imapi2/nf-imapi2-idiscrecorder2-acquireexclusiveaccess).
- Apple SDK headers in
  `/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk/System/Library/Frameworks/DiscRecording.framework/Headers/`:
  `DRCoreDevice.h`, `DRCoreBurn.h`, `DRCoreTrack.h`, `DRTrack.h`.
- [libburn project](https://dev.lovelyhq.com/libburnia/libburn),
  [API declarations](https://dev.lovelyhq.com/libburnia/libburn/raw/branch/master/libburn/libburn.h).
- EAC 1.8's writing behaviour: its choice between native writing and cdrdao,
  the cdrdao TOC files and command lines it produces, the audio it sends and the
  effect of its write offset. Its native writing is not treated as a complete
  writer specification.
