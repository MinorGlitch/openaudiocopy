# Gap-silence analysis and audition

**Action → Test Gaps On Silence (F3)** measures every audio-track pregap,
independently of selection and extraction checkboxes. It first discovers
missing gaps and the relevant following data-track boundaries with the
configured A/B/C strategy and accuracy. Partial discovery can continue. Unknown
gaps show **Inconclusive**, and known zero-length gaps show **No gap**. The
operation leaves extraction geometry, PCM, metadata, checksums and logs
unchanged.

The table starts automatically and keeps EAC's **Gap before track**,
**Length**, **Silence** and **Peak Level** columns. **Result** distinguishes
silent audio, audio containing nonzero samples and incomplete measurements.
Cancel waits for the reader to release the drive. Close replaces Cancel when
analysis finishes. To listen, select a nonempty known gap and choose **Play
gap**. Stop and closing release the shared playback service before another
drive operation starts. Audition rereads that interval. It neither keeps nor
claims to verify the earlier read. Audition never fills a missing corrected
boundary with invented silence.

## Measurement and ownership

- `core/pcm/silence.py` measures a contiguous stream of stereo PCM frames. A
  silent frame has two exactly zero signed 16-bit channels. There is no
  threshold. Silence percentage counts those frames. Peak is the largest
  absolute channel sample, divided by 32768 for percentage display, and
  `-32768` is handled safely. The result also holds the first and last nonzero
  positions and the observed coverage.
- `core/analysis/gaps.py` reads each half-open INDEX 00 to INDEX 01 interval
  using `read_samples`, the same sample correction and optional `SecureReader`
  as extraction. The nominal batch is 20 sectors, capped by the device limit.
  Reading continues after sound is found, so peaks and percentages cover the
  whole gap.
- Missing boundary samples stay marked as unavailable and never count as
  measured zero. Partial transfers, suspicious audio from the secure reader and
  ordinary read errors make that gap inconclusive. Later gaps can still be
  tested. The UI never shows a partial measurement as a whole-gap percentage.
- `audio_regions()` excludes data tracks and intersession holes. Negative-LBA
  samples are not assumed readable, and a device refusal gives an inconclusive
  result. The analysis does not assume an overread capability.
- `application/gaps.py` owns one session for the analysis, validates the loaded
  layout and checks hardware media identity again after the last measurement.
  Cancellation, changed media and fatal device errors discard the run.
- `ui/reading_settings.py` resolves extraction and analysis settings in one
  place, including per-drive offsets, C2, cache handling and recovery quality.
  Analysis records the applied correction. The listening source uses that same
  correction. Listening is ordinary sequential playback and starts no new
  secure-read pass.
- The Qt dialog owns its worker, progress, results and audition lifetime.
  Results are bound to the original drive and disc snapshot. The analysis
  writes no intermediate audio files and adds no persistence format, provider
  request or audio backend.

## Virtual use and validation

Use **Virtual CD Drive** with the full album or any short album. Ordinary gaps
are silent. **Hidden audio before track 01** places a two-second quiet chord
between one-second silent margins in the first pregap. The program area is
unchanged, so the independently frozen AccurateRip and CTDB records still
apply. **Recoverable gap read errors** damages one acquisition and marks it
with C2 warnings, and Secure mode recovers the silence from independent clean
rereads. **Unreadable gap** stays inconclusive. **Disc removed during reading**
discards the analysis. All of them use the ordinary hardware session and the
closed demo transport.

Tests cover exact-zero and one-LSB signals, both channels, the final frame,
chunk-size independence, unknown and empty gaps, offsets, padding, read
failures, secure recovery, cancellation, media identity, all demo albums,
automatic and partial discovery, queued transport actions and exact
selected-gap audition with a clocked output. Validation on a physical CD and
through speakers still needs hardware.
