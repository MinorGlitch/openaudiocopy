# Gap-silence analysis and audition

**Action → Test Gaps On Silence (F3)** measures every audio-track pregap,
independently of selection and extraction checkboxes. Missing gaps and relevant
following data-track boundaries are discovered first using the configured A/B/C
strategy and accuracy. Partial discovery can
continue: unknown gaps remain **Inconclusive**, while known zero-length gaps say
**No gap**. The operation does not change extraction geometry, PCM, metadata,
checksums or logs.

The automatically started table retains EAC's **Gap before track**, **Length**,
**Silence** and **Peak Level** columns. **Result** distinguishes silent audio,
audio containing nonzero samples and incomplete measurements. Cancel waits for
the reader to release the drive. Close replaces Cancel when analysis finishes.
Select a nonempty known gap and choose **Play gap** to listen; Stop and closing
release the shared playback service before another drive operation starts.
Audition rereads that interval; it does not preserve or claim to verify the earlier
read. A missing corrected boundary cannot be auditioned by inventing silence.

## Measurement and ownership

- `core/pcm/silence.py` measures a contiguous stream of stereo PCM frames. A
  silent frame has two exactly zero signed 16-bit channels; there is no threshold.
  Silence percentage counts those frames. Peak is the largest absolute channel
  sample, divided by 32768 for percentage display, including `-32768` safely.
  First/last nonzero positions and observed coverage remain available in the result.
- `core/analysis/gaps.py` reads each half-open INDEX 00–INDEX 01 interval using
  `read_samples`, the same sample correction and optional `SecureReader` as
  extraction. The nominal batch is 20 sectors, capped by the device limit. Reading
  continues after sound is found, so peaks and percentages cover the whole gap.
- Missing boundary samples remain marked as unavailable. They never count
  as measured zero. Partial transfers, suspicious audio from the secure reader and
  ordinary read errors make that gap inconclusive; subsequent gaps can still be tested. The UI does not
  display a partial measurement as a whole-gap percentage.
- Data tracks and intersession holes are excluded through `audio_regions()`.
  Negative-LBA samples are not assumed readable: a device refusal produces an
  inconclusive result. No overread capability is invented.
- `application/gaps.py` owns one session for the analysis, validates the loaded
  layout and checks hardware media identity again after the last measurement.
  Cancellation, changed media and fatal device errors discard the run.
- `ui/reading_settings.py` resolves extraction and analysis settings in one place,
  including per-drive offsets, C2, cache handling and recovery quality. Analysis
  records the applied correction. The listening source uses that same correction;
  listening remains ordinary sequential playback, not a new secure-read pass.
- The Qt dialog owns its worker, progress, results and audition lifetime. Results
  are bound to the original drive/disc snapshot. No intermediate audio files,
  persistence format, provider request or additional audio backend is introduced.

## Virtual use and validation

Use **Virtual CD Drive** with the full album or any short album. Ordinary gaps
are silent; **Hidden audio before track 01** places a two-second quiet chord
between one-second silent margins in the first pregap. The program area is
unchanged, preserving independently frozen AccurateRip/CTDB records. **Recoverable
gap read errors** damages one acquisition and marks it with C2 warnings; Secure
mode recovers the silence from independent clean rereads. **Unreadable
gap** remains inconclusive. **Disc removed during reading** discards the analysis.
All use the ordinary hardware session and closed demo transport.

Tests cover exact-zero and one-LSB signals, both channels, the final frame,
chunk-size independence, unknown/empty gaps, offsets, padding, read failures,
secure recovery, cancellation, media identity, all demo albums, automatic/partial
discovery, queued transport actions and exact selected-gap audition with a
clocked output. Physical CD and audible speaker validation remain hardware work.
