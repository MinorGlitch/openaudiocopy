# OpenAudioCopy Drive Check

A small test bench that runs OpenAudioCopy's own drive code (its device
adapters, native readers, detection, extraction and writing services) against
a real optical drive, one test at a time, and writes a report to compare
drives and platforms. It reimplements nothing: every test calls the same
functions the application calls.

Drive Check keeps its own state. It does not read or change OpenAudioCopy's saved
drive settings, offsets, library or preferences. Temporary files (extraction
output, writing reports, web cache) go to a temporary folder that is deleted
when the window closes.

## Running it

From a checkout of the repository, with [uv](https://docs.astral.sh/uv/):

```sh
uv sync                         # once; the development tools include Drive Check
uv run openaudiocopy-drive-check
# or
uv run python -m openaudiocopy_drive_check
```

The `Installers` workflow also builds Drive Check on its own: a tar.gz and an
AppImage for Linux x86_64 and aarch64, a portable zip for Windows x86_64 and
arm64, and a universal macOS disk image. Unpack it and run
`openaudiocopy-drive-check`; nothing else needs installing. See
[packaging](../../docs/development/PACKAGING.md).

The window lists only real drives. `--virtual` adds the virtual drive and
selects it, for a dry run of the bench without hardware. `--virtual-album` and `--virtual-condition` choose its disc and
condition, as in OpenAudioCopy's `--virtual-disc` mode.

- **Linux**: your user needs read access to the drive (`/dev/sr0`), usually by
  being in the `cdrom` or `optical` group. Density opens the drive for
  writing too. Vendor commands (D4, D5, D8) start a root helper through
  `pkexec`, which asks for an administrator password once per run; without
  `pkexec`, or inside Flatpak, those tests report the missing rights.
- **Windows**: run from an ordinary terminal; the drive is opened through the
  SCSI pass-through. Some tests need the drive to be idle: close Explorer
  windows and media players that use the disc.
- **macOS**: the drive is read through exclusive access to the disc when
  available, otherwise through the CD ioctls; the Drive identity test shows
  which one is in use (its transport field). macOS may ask for permission the
  first time a terminal accesses removable media.

## Using it

1. Choose the drive. Its model, firmware and the loaded disc appear under the
   picker.
2. Insert an audio CD (a blank CD-R or CD-RW for the writing tests).
3. Press **Run all safe tests**, **Run tests that change the drive** (all of
   them except the writing tests, confirmed once together), or a row's
   **Run** button. **Skip test** stops the running test and goes on with the
   next; **Cancel** also drops the queued ones. **Clear log** empties the log.
   A Secure rip first runs Detect Read Features if it has not passed yet.
4. Tick **Allow online lookups** to let the AccurateRip and CTDB tests, and
   AccurateRip verification in the extraction test, use the internet.
5. **Export report…** writes a Markdown and a JSON file with the same name.
6. **Compare with report…** loads an earlier JSON report. A test that passed
   then and fails now shows "Failed · was Passed" in bold, a fixed one shows
   what it was, and the log lists both after each run. Compare on the same
   drive and disc; the log says when the report came from another one.

Statuses: *Passed* (it worked), *Failed* (something went wrong: the detail
and the log say what), *Not supported* (the drive, disc or system lacks the
feature), *Skipped* (it could not run now: no disc, online lookups off, not
confirmed), *Cancelled*.

## Tests

Read-only tests only read from the drive and the disc. They make up **Run
all safe tests**.

| Group | Test | What it calls |
| --- | --- | --- |
| Discovery & media | Discover drives | `HardwareService.discover` |
| | Drive identity | `HardwareService.identity` |
| | Load disc and TOC | `application.media.check_disc` |
| | Reload unchanged disc | `HardwareService.load(current=…)` |
| Reading | Read sectors | `HardwareDrive.open` and `read` |
| | Repeat read matches | the same, twice with a read between |
| | Secure extraction of one track | `application.extraction.extract` (Secure mode, tray left unlocked, speed unchanged) |
| Read commands | Read with MMC 1–4, Read10 | `HardwareSession.use_read_method`, compared with MMC 1, Big Endian and swapped channels recognised |
| | Autodetect read command (MMC, Read10) | `detection.read_method.detect_read_method` without Density and vendor commands |
| Edges/overread | Read before sector 0 | `HardwareSession.read_edge`, finding the first pregap with `discover_hidden_audio` when the TOC does not reach below 0 |
| | Read past the lead-out | `HardwareSession.read_edge` |
| | Detect overreading | `detection.run.detect_overread` |
| Offsets/AccurateRip | Detect read offset | `application.offsets.detect_read_offset` (an offset test CD offline; another CD needs online lookups) |
| | Published drive offset, AccurateRip and CTDB lookups | `lookup_offset`, `AccurateRipProvider.lookup`, `CTDBProvider.lookup` (online only) |
| Gaps/hidden audio | Read raw subchannel (Q) | `HardwareSession.read_subchannel` and `decode_position` |
| | Find hidden audio before track 1 | `application.hidden_audio.discover_hidden_audio` |
| | Detect gaps and indices | `application.layout.discover_drive_layout` |
| Metadata | Read CD-Text; catalog number and ISRCs | `application.disc_metadata.read_disc_metadata` |
| Speed | Read current speed | `HardwareSession.read_speed` |
| C2 | Read with C2 pointers | `HardwareDrive.inspect` and `read(c2=True)` |
| | Examine C2 Feature | `detection.c2_examination.examine_c2` (reads the whole disc when it finds no C2 errors) |
| Writing | Inspect recorder and disc | `WritingService.discover` and `inspect` |

## Tests that change the drive

These ask for confirmation every time and never run with **Run all safe
tests**. Declining sends nothing to the drive.

| Test | What it changes |
| --- | --- |
| Read with Density | MODE SELECT switches the block mode to 2352-byte audio; the former mode is restored when the session closes |
| Read with vendor commands (D4, D5, D8) | vendor opcodes; another maker's drive may misread them, and a 12-byte D8 can hang some NEC drives. Linux asks for an administrator password |
| Autodetect read command (all, with vendor) | may use Density and the vendor commands |
| Detect Read Features, with and without D8 lead-out | probes every read speed, then returns to automatic speed; takes minutes |
| Find selectable read speeds; Set read speed and restore | set the read speed, then put back the speed the drive had |
| Lock and unlock the tray; Eject; Close the tray | the tray |
| Test CD-R capacity | a simulated write of 95 minutes on a blank disc; nothing is recorded |
| Simulated write (test write) | a simulated write of EAC's offset test CD on a blank disc |
| Quick-erase CD-RW | **erases** the CD-RW |
| Write offset test CD | **burns** the offset test CD on a blank disc, with no write offset; run Detect read offset with it afterwards to measure the combined offset |

## Sharing results

Export the report after a run and send both files. The report lists the
platform, OS, Python and Qt versions, the OpenAudioCopy version and git
commit, the drive's identity and firmware, the disc's TOC and every test's
status, detail, duration and measured facts, with the log. Home and
temporary folders and the account name are replaced (`~`, `<temp>`,
`<user>`) before the files are written. Name the files after drive and
platform, for example `drive-check-plextor-px-760a-windows.md`.
