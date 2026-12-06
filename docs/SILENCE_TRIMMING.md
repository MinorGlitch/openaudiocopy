# Silence trimming and checksum coverage

**EAC Options → Extraction → Delete leading and trailing silent blocks** enables
trimming. It is disabled by default. Ordinary track, catalog, range and index
extraction use the same implementation, for WAV and every encoder. Testing uses
that implementation too, without publishing audio.

A silent block is exactly one CD sector: 588 stereo frames, or 2352 zero bytes.
Both channels must be zero throughout. Windows start at the selected output
file's logical origin, after read-offset correction and missing-sample handling.
Only complete leading and trailing silent sectors are removed; interior silence
and an incomplete final sector remain. Decisions do not depend on read packet size.
Entirely silent input becomes a valid zero-frame file, with its zero output length
reported in the log. Removing padded silence does not turn incomplete read coverage
into a complete read or a successful verification.

Image extraction preserves silence, matching EAC's image/CUE behavior. Track
extraction that also creates a CUE sheet preserves it as well: the effective plan
reports that trimming is disabled to preserve disc indices. This native extension
avoids exporting timing references to audio that was removed. Standalone trimmed
files are not suitable substitutes for the original CUE layout.

## Pipeline and ownership

The order is selection/offset correction → trimming → catalog fade-out/fade-in →
optional peak normalization → WAV or encoding. Fade positions use the shortened
file's actual length. Normalization's measured source peak is unchanged by removing
exactly zero samples. No additional drive read is needed.

`core/pcm/trimming.py` finds boundaries using bounded buffering.
`core/models/trimming.py` describes the measured input and retained interval.
`core/extraction/processing.py` owns the shared transform and separate digests.
When trimming or normalization is enabled, the job stages raw selected PCM once,
then renders the retained interval into the ordinary output spool. Scratch lifetime
belongs to the caller's context manager; cancellation, skipped tracks and failures
remove temporary data. Retry encodes already-rendered PCM without trimming again.

The extraction plan retains source geometry. Actual output geometry lives in each
processing result and output digest. `core/planning/rendered.py` projects source
spans into the retained interval for saved-audio audition and error positions.
CTDB repair verifies patched source audio before rendering through the same pipeline.
Repair can change trim boundaries; the results window refreshes audition from the
replacement outputs while retaining the original read results and log section.

## CRCs and verification

Every CRC includes all zero words in its stated interval. There are three scopes:

- Original read: selected source PCM before trimming or DSP. Native checksum history,
  read coverage and Test/Copy comparisons retain these results.
- Retained source: PCM after boundary trimming, before fades and normalization.
  For trimmed extraction, this is the human log's standard Test CRC / Copy CRC,
  consistent with EAC's extraction scan position.
- Output: final rendered PCM, with full-byte CRC, MD5 and SHA-256 integrity checks.

Logs additionally label source and output CRCs when trimming is enabled. A raw-read
mismatch cannot become a match merely because trimming produces equal output.
AccurateRip and CTDB still describe the original disc audio; source verification is
labelled accordingly whenever output processing is enabled. Repair records its
own validation and output checksums, never a replacement successful drive read.
The manifest preserves all three scopes, trim counts, source/output peaks and gain.

## Offline virtual workspace

Use **Help → Virtual CD drive…**, choose the short album and Clean disc, enable
trimming and extract tracks with gaps appended to the previous track. Quiet pregaps
are removed at file ends while frozen AccurateRip/CTDB responses still verify the
source. Index extraction also exercises fully silent files; image/CUE retains
those intervals. The full album and CD Extra use the same pipeline. No new simulator
algorithm or runtime verification expectations are needed. Future encoders receive
the same rendered PCM file and must preserve its actual length and digest.

## Validation result

The full macOS suite passed: 2,674 tests. All 88 focused trimming, encoding, repair,
audition and offline-demo checks also passed in the Linux container. Ruff lint and
format checks and Pyrefly passed. Two independent verifiers completed; the repair
review found a stale audition range after replacement, which was fixed and retested.
Physical-drive and Windows runtime checks were not part of this milestone.
