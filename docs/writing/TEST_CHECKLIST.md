# CD writing: physical test checklist

The virtual recorder, the renderer tests and the MMC contract tests check what
OAC sends and how it reads the result back. Only a real drive shows whether a
drive accepts it and whether players and other programs read the disc. Use a
**CD-RW**. Every test below erases it first, so a failed raw write costs only
an erase.

## Before starting

- [ ] Rebuild the native writer: `uv sync --reinstall-package openaudiocopy-writer`.
- [ ] Note the drive model and firmware (CD Information in the CD Layout Editor).
- [ ] Have `cdrdao` and `cd-info` (libcdio) available for independent checks:
  `cdrdao disk-info --device /dev/sr0` shows sessions, "Appendable" and
  "Start of new session"; `cd-info /dev/sr0` shows sessions, tracks and
  CD-Text.
- [ ] Prepare three short projects (two or three tracks each, a few minutes
  in all), one with CD-Text, one with a track under four seconds.
- [ ] Full Erase CD-RW before each numbered group below.
- [ ] After each write, keep the saved write report (its path is in the result)
  and the output of the two tools. Send them back with any failure.
- After a test write or Test CD-R Capacity, reload the disc before reading its
  status. Some drives keep reporting the test as an unfinished session until
  then, and cdrdao warns about this too. The disc itself is untouched.
- cdrdao's "Start of new session" is 150 sectors after the address OAC uses.
  `cdrecord -msinfo` (libburn's cdrskin on Linux) prints OAC's address as its
  second number.

## 1. Detection

- [ ] Refresh with a blank CD-RW. In Write Options, **Close mode** and **First
  track number to be written** are enabled. If they are disabled, the drive
  does not report raw writing; note that and skip the raw groups.
- [ ] CD Information shows "Empty" and the ATIP lead-in.

## 2. Ordinary first session (libburn, as before)

- [ ] Write a project with CD-Text, **Close CD**, first track 1. Read-back:
  Matched.
- [ ] `cd-info` shows one session, the tracks and the CD-Text.

## 3. First session left open (libburn)

- [ ] Write a project with **Leave CD open**. Read-back: Matched.
- [ ] `cdrdao disk-info`: Appendable yes, and "Start of new session".
- [ ] OAC's CD Information: "Open Session"; Write Options offers the next
  track number after the last one.

## 4. A second session (raw writer)

On the disc from group 3:

- [ ] Write the second project with **Close CD**. The progress dialog runs
  through "Writing" and "Finishing disc". Read-back: Matched.
- [ ] Track numbers continue the first session's.
- [ ] `cdrdao disk-info` / `cd-info`: two sessions, the disc no longer
  appendable; the second session's tracks start where OAC said (its first
  track's INDEX 01 is 4,650 sectors after the first session's lead-out end,
  which is the first lead-out start plus 6,750).
- [ ] The CD loads in OAC's main window with all tracks; a CD player plays
  the first session.
- [ ] CD-Text of the second session, if any, shows its own track numbers in
  `cd-info`. Many drives return CD-Text only from the first session's lead-in
  and refuse to read a later lead-in; then this cannot be checked, and group 5's
  raw first session with CD-Text checks the raw writer's CD-Text instead.

## 5. A raw first session left open, then another

- [ ] Write a project with a track under four seconds (answer Yes to EAC's
  question), CD-Text and **Leave CD open**. OAC writes this first session raw.
  `cd-info` shows its CD-Text.
  Read-back: Matched; the short track's length is exact (`cd-info`).
- [ ] `cdrdao disk-info`: Appendable yes. `cdrecord -msinfo`'s second number
  equals the lead-out start + 6,750 + 4,500 + 150 (cdrdao's "Start of new
  session" is 150 more). This checks OAC's own B0 pointer.
- [ ] Write the third project as a later session. Read-back: Matched.
- [ ] Open the disc in another program (`cd-info`) and confirm it reads both
  sessions without errors.

## 6. First track number on a blank disc

- [ ] Write with **First track number to be written** = 5 (libburn).
  `cd-info`: tracks 5 onwards; CD-Text belongs to those numbers.
- [ ] Repeat with a short track as well, so the raw writer numbers it.

## 7. Test write and cancelling

- [ ] **Only Test Write** with a short track (raw): the disc stays blank
  afterwards.
- [ ] Start a raw write and cancel it during "Writing": OAC reports Cancelled,
  the tray opens afterwards, and the CD-RW erases normally.
- [ ] During a raw write the tray stays locked; it opens after the write.

## 8. Speeds and refusals

- [ ] Choose a write speed for a raw write; it is used, or the warning says
  the drive chose its own.
- [ ] With a drive that lacks raw writing (if one is available): OAC refuses
  a short track or a disc left open with its explanation and attempts no
  write.

## 9. Overburn (optional, CD-R only when the rest passes)

- [ ] Run Test CD-R Capacity and save the type.
- [ ] Only Test Write a project just past the nominal capacity: the tested
  capacity question appears, and the simulation completes or reports where
  the drive stopped.

## Windows and macOS, on those machines later

- [ ] Windows: the writer builds; CD Information of a disc left open shows
  its sessions; a later session through IMAPI2. Check that `WriteMedia2`
  takes the lead-in address as OAC passes it, and that IMAPI2 prepares an
  appendable disc at all.
- [ ] macOS: the writer builds; the raw transport obtains exclusive access to
  a blank disc; groups 4 to 7 as on Linux.
- [ ] Windows and macOS: Only Test Write leaves a blank disc blank, since it
  goes through OAC's raw writer; Test CD-R Capacity completes or reports where
  the drive stopped; OAC writes a project just past the nominal capacity only
  after the question, closes the disc, and refuses Leave CD open for it.

## What a failure report needs

A failure report needs the step, the saved write report, the diagnostics shown
in the result, and the output of `cdrdao disk-info` and `cd-info` for the disc
afterwards.

## Results: Linux, 2026-12-05

One USB DVD writer and CD-R discs from one manufacturer, four discs, no CD-RW.
Every write read back Matched with write offset 0 and read correction 0, so
this drive's offsets cancel. Absolute sample placement, which needs the offset
test CD, is still to be measured.

| Group | Result |
| --- | --- |
| 1. Detection | Passed |
| 2. Ordinary first session | Passed, with CD-Text, as part of group 6 |
| 3. First session left open | Passed: Appendable, Open Session, track 4 offered |
| 4. A second session | Passed: tracks continue at 4, INDEX 01 4,650 after the first lead-out end. The drive reads CD-Text only from the first session, so the second session's could not be checked |
| 5. Raw first session, then another | Passed: 3-second track exact, CD-Text read by `cd-info`, `cdrecord -msinfo` 15000 as expected |
| 6. First track number | Passed with libburn and with the raw writer and a short track |
| 7. Test write and cancelling | Only Test Write left the disc blank. Cancelling and the tray lock were not tested (no CD-RW) |
| 8. Speeds | 16x was accepted for a raw write |
| 9. Overburn | Test CD-R Capacity reached 376,870 sectors (overburn capacity 82:44). The drive then reported an unfinished session until the disc was reloaded; OAC now reads that state instead of failing. No overburn write was made |

Not tested: playback in a CD player, cancelling, the tray lock during a raw
write, Windows and macOS.
