# Hidden audio before track 1

**Action → Hidden Audio Before Track 1…** discovers the first pregap if needed,
checks whether it extends before disc-relative sector zero, and measures its
audio. The window shows length, silence percentage, peak and read result.
**Play gap** auditions the confirmed interval. **Copy WAV…** and **Copy
compressed…** save it separately through the normal range-extraction pipeline.
Unchecked tracks do not prevent this operation.

The action starts its own bounded discovery even when ordinary gap detection
has not succeeded. It calibrates against the first INDEX 01 transition, including
negative positions, then uses the shared boundary checks to establish the initial
pregap before extending it. This also works for a single track starting at sector
zero with a nonzero subchannel reporting offset. If raw Q is unavailable, ordinary
B/C discovery can still supply a positive-address pregap. A zero TOC start alone
never proves that there is no hidden audio; an unreadable negative prefix remains
unconfirmed.

The main track list also shows an inline notice when the TOC places track 1
after sector zero, or discovery has confirmed a nonempty first pregap. An
unknown boundary is labelled as such; the TOC start is not a sound measurement.
Known gaps show their duration and remain **Not checked** until analysis.
Results from either hidden-audio analysis or **Test Gaps On Silence** update
the notice for the current insertion only.

The notice states whether an ordinary track copy includes or omits this region
under the current gap policy and checked-track selection. **Analyze…** opens
the existing inspection workflow, which also copies the hidden audio. The
notice has no listen or copy buttons of its own: playback, range copy and the
inspection workflow already cover them. Images still include the discovered
first pregap, independently of the ordinary track-copy policy. No automatic audio
scan, extra output file or mandatory dialog is introduced on disc insertion.

Discovery updates only the loaded insertion's geometry. It preserves metadata,
checked tracks, track numbers, TOC starts, disc identifiers and verification
windows. Gap analysis reads audio but does not verify it against a database.
Copying performs its own reads using the configured recovery and sample-offset
settings. A hidden-audio-only output does not contain complete program tracks,
so AccurateRip and CTDB cannot establish a complete track/disc match for it.

## Extent and readability

Regular A/B/C discovery preserves the usual first pregap starting at LBA 0.
The hidden-audio workflow additionally checks the bounded −150 through −1 sector
interval, extending backwards only through contiguous, confirmed first-track
INDEX 00 positions. It reuses Method A's subchannel-address calibration and the
saved gap accuracy policy. A shared work/time budget includes calibration and
the subsequent scan. Without a confirmed correction, only exact addressed Q is
accepted. Negative probing uses raw Q; it does not start drive playback in an
area whose audio type is still unknown.

Q validation includes CRC, actual position, track, index and audio control.
Countdowns ending at either zero or one are accepted consistently per track;
they never shift an absolute boundary. Rejected positions cannot establish a
countdown convention. Reaching −150 means reaching the supported MSF limit,
not proving the physical lead-in transition.

Unsupported commands, unreadable positions, stale Q or exhausted limits preserve
the confirmed usable extent. The window states when earlier positions could not
be confirmed. Cancellation, removal, permission errors and malformed native
transfers keep their normal failure meanings. Valid Q does not prove readable
PCM: incomplete audio measurement remains **Inconclusive**, never **Silent**.

A later unknown audio or data pregap does not invalidate an already known
first-track INDEX 00 interval. Uncertain program audio before a data track remains
excluded. Track/range planning only accepts audio inside known regions.

## Other output arrangements

- **Append Gaps To Next Track** includes the discovered hidden audio with track 1.
  Leave Out and Append To Previous retain their existing meanings.
- Image extraction includes the discovered first pregap. CUE positions are
  relative to the actual image start: an image beginning at −150 with INDEX 01
  at sector 300 has `INDEX 00 00:00:00` and `INDEX 01 00:06:00`.
- A sheet for track files with gaps left out or appended to the previous track
  describes the omitted first pregap with `PREGAP`, counted from sector 0 as
  EAC counts it: `PREGAP 00:04:00` for the same disc. The 150 sectors before
  sector 0 are named in a `REM WARNING`; see
  [the CUE format](AUDIO_OUTPUT.md#cue-sheet-format).
- When discovery could confirm the first pregap only part of the way back, for
  example from −75 although every first pregap begins at −150, the image and
  its sheet start at −75 and the sheet's `REM WARNING` names the 75 sectors
  that are not included.
- Index-based extraction keeps confirmed negative INDEX 00 audio rather than
  clipping it at zero.
- A separate hidden-audio copy uses range logs and whole-output CRCs. Its signed
  source interval is retained in the log and manifest. It does not invent a
  track zero or move ordinary verification windows.

## Architecture and validation

`core/layout/first_pregap.py` owns bounded discovery. The application service
opens media-checked sessions and reuses gap measurement. The UI reuses the gap
table, shared playback and range-save workflow. Native adapters preserve signed
sector addresses, split transfers at zero and check every returned byte count.
Windows uses bounded SCSI READ CD for negative positions; macOS uses the selected
subchannel area's 96-byte addressing unit. Linux uses the same READ CD builder.

Offline scenarios include ordinary hidden audio, extended hidden audio, a partly
discoverable beginning, and confirmed positions with unreadable PCM. Tests cover
discovery limits, cancellation, stale and damaged Q, calibration, native transfer
boundaries, UI state, audition, WAV/encoded output, image/index CUE positions and
unchanged frozen AccurateRip/CTDB expectations. Actual negative-address support
still needs physical drive validation.

## References

EAC's gap detection and its first-track CUE `PREGAP` cover only conventional
positive addresses; they do not measure a physical first INDEX 00 transition.

[CUERipper](https://github.com/gchudov/cuetools.net/blob/master/CUETools.Ripper.SCSI/SCSIDrive.cs)
initializes the first INDEX 00 at zero and adjusts subsequent pregaps during
scanning. [cdrdao](https://github.com/cdrdao/cdrdao/blob/master/dao/CdrDriver.cc)
also begins first-session pregap ripping at zero and documents the two countdown
conventions. OAC preserves that usable interval while permitting bounded,
explicitly confirmed negative extension.
