# Silence trimming and checksum coverage

**EAC Options → Extraction → Delete leading and trailing silent blocks** enables
trimming. It is off by default. Ordinary track, catalog, range and index
extraction use the same implementation, for WAV and every encoder. Testing uses
that implementation too, without publishing audio.

A silent block is exactly one CD sector: 588 stereo frames, or 2352 zero bytes.
Both channels must be zero throughout. Blocks are counted from the selected
output file's logical origin, after read-offset correction and missing-sample
handling. Trimming removes only complete leading and trailing silent sectors.
Interior silence and an incomplete final sector stay. Decisions do not depend
on read packet size. Entirely silent input becomes a valid zero-frame file, and
the log reports its zero output length. Removing padded silence does not turn
incomplete read coverage into a complete read or a successful verification.

Image extraction keeps silence, as EAC does for images and CUE sheets. Track
extraction that also creates a CUE sheet keeps it as well. The effective plan
reports that trimming is disabled to keep the disc indices. This OAC extension
stops a CUE sheet from giving times in audio that was removed. Trimmed files
cannot stand in for the original CUE layout.

## Pipeline and ownership

The steps run in this order: selection and offset correction, trimming, catalog
fade-out and fade-in, optional peak normalization, then WAV writing or
encoding. Fade positions use the shortened file's actual length. Removing exact
zero samples does not change the source peak that normalization measures. No
additional drive read is needed.

`core/pcm/trimming.py` finds boundaries with bounded buffering.
`core/models/trimming.py` describes the measured input and retained interval.
`core/extraction/processing.py` owns the shared transform and separate digests.
When trimming or normalization is enabled, the job stages the raw selected PCM
once, then renders the retained interval into the ordinary output spool. The
caller's context manager controls how long the scratch data lives, and
cancellation, skipped tracks and failures remove it. A retry encodes the
already-rendered PCM and does not trim it again.

The extraction plan keeps the source geometry. Each processing result and
output digest records the actual output geometry. `core/planning/rendered.py`
projects source spans into the retained interval for saved-audio audition and
error positions. CTDB repair verifies patched source audio before rendering it
through the same pipeline. Repair can change trim boundaries. The results
window then refreshes audition from the replacement outputs and keeps the
original read results and log section.

## CRCs and verification

Every CRC includes all zero words in its stated interval. There are three scopes:

- Original read: selected source PCM before trimming or DSP. Native checksum
  history, read coverage and Test/Copy comparisons keep these results.
- Retained source: PCM after boundary trimming, before fades and normalization.
  For trimmed extraction, this is the human log's standard Test CRC / Copy CRC,
  consistent with EAC's extraction scan position.
- Output: final rendered PCM, with full-byte CRC, MD5 and SHA-256 integrity checks.

When trimming is enabled, logs also give labelled source and output CRCs. A
raw-read mismatch cannot become a match because trimming produces equal output.
AccurateRip and CTDB still describe the original disc audio. Whenever output
processing is enabled, their results are labelled as source verification.
Repair records its own validation and output checksums and never presents them
as a new successful drive read. The manifest keeps all three scopes, trim
counts, source and output peaks and gain.

## Offline virtual workspace

Use **Help → Virtual CD drive…**, choose the short album and Clean disc, enable
trimming and extract tracks with gaps appended to the previous track. Trimming
removes the quiet pregaps at the file ends, and the frozen AccurateRip and CTDB
responses still verify the source. Index extraction also produces fully silent
files, and image and CUE output keeps those intervals. The full album and CD
Extra use the same pipeline. Trimming needs no new simulator algorithm and no
verification expectations computed at runtime. A future encoder receives the
same rendered PCM file and must keep its actual length and digest.

## Validation result

All 2,674 tests of the full macOS suite passed. All 88 focused trimming,
encoding, repair, audition and offline-demo checks also passed in the Linux
container. Ruff lint and format checks and Pyrefly passed. Two independent
verifiers reviewed the work. The repair review found a stale audition range
after replacement, which was fixed and retested. Physical-drive and Windows
runtime checks were not part of this milestone.
