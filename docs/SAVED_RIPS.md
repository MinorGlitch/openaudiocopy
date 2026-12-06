# Verify and repair saved rips

Open **Tools → Verify Saved Rips…**. Add CUE sheets, or select the WAV/FLAC/ALAC
tracks of a complete album. Verification reads the saved files; it does not
open a CD drive or change the audio. The tool opens in its own nonmodal window,
which stays open when the inserted disc changes. Opening it again brings the
existing window forward for the current workspace.

For track files without a CUE, confirm their order, the first track's sector
address and that gaps were appended to the preceding track. File tags cannot
establish the original disc layout. Use a CUE when that information is unknown.
The list can be reordered before adding the album.

**Verify / resume** checks the selected album. **Verify queued albums** processes
the queue in order, retaining each album's result if another album fails.
**Work offline** uses cached service responses. Lookup failures, an absent disc,
unconfirmed matches and actual mismatches remain separate results.

## Supported layouts

- Stereo, 44.1 kHz, 16-bit WAV and FLAC with complete CD-sector lengths.
- An audio image and CUE, or a CUE referencing multiple audio files, including
  EAC's noncompliant layout with INDEX 00 in the preceding file.
- Complete, ordered track files with gaps appended to the preceding track.
- Stored first-track pregap audio is preserved. Verification uses the program
  area beginning at INDEX 01 and the existing service-specific boundary rules.

Missing files, repeated references to the same file, omitted interior gaps,
synthetic POSTGAPs and incomplete sectors are rejected. There is no guessing or
silence insertion to make an album fit a database record. Unicode CUE sheets
are decoded strictly; Western European encoding can be selected explicitly.

The CUE must describe the complete audio program. A CUE that omits a data session
cannot reproduce that session's original AccurateRip disc identifier. Saved-rip
verification currently does not recover a missing mixed-mode/multisession TOC.
MP3 and other lossy files are not accepted for disc verification or repair.

AccurateRip checks the stored track alignment. CTDB also uses its existing
bounded comparison-offset search. A match covers that service's checksum
window, not every excluded edge sample or the container's tags. A CTDB
comparison offset does not shift the saved audio.

Verification decodes each input file once from beginning to end before accepting
any results. This checks the declared audio length and the FLAC stream's MD5
when present, including images containing several tracks. Stored first-track
pregap audio is decoded for file validation but stays outside the program
checksums. Progress includes all decoded audio.

## Reviewed repair

Choose a confirmed CTDB reference and click **Check repair**. This calculates
the proposed corrections without changing the files. Review the corrected
stereo-frame count, then choose **Repair and replace** to apply them.

Repair uses the same portable CTDB decoder as repair after extraction. It checks the
complete reference CRC and every supplied recovery-signature lane. Every final
WAV/FLAC/ALAC file is decoded and compared with the expected corrected PCM; the album
is then checked again against the same AccurateRip and CTDB responses.

Files retain their names, CUE layout and metadata. WAV chunks outside the audio
data are preserved. FLAC tags, repeated values, artwork and other metadata blocks
are retained; STREAMINFO and seek information are regenerated for the new
encoding. Stale FLAC ReplayGain/R128 tags are removed from the album and can be
recalculated with the ReplayGain workflow.

Replacement starts only after all files have passed validation. The existing
publication journal retains temporary originals for rollback, then removes
them after completion. Album files must be on one filesystem. Changed inputs
or destinations stop the operation. Cancellation during verification or repair
preparation leaves the originals intact; interrupted publication can be resumed
from the saved queue. **Remove** discards an unfinished job safely, or removes
its queue entry after completed cleanup. It does not delete published audio.

The original verification findings remain in the report. A separate repair
section records the reference, corrections and rechecked outputs, with explicit
Prepared/Published status. **Save report…** exports text or JSON. These are
saved-file reports, not extraction logs: they make no claims about drive reads,
Test & Copy, extraction quality or speed.

## Offline example

With the virtual workspace active, open **Verify Saved Rips…** and choose
**Add virtual rip**. This creates a normal WAV image and CUE containing one
deliberate audio error. Verification and repair use the virtual album's frozen
service responses through the ordinary providers. Real-drive caches, settings
and live services are not involved. The quick test album and the full
12-track album use the same path; the latter takes longer to generate.

## Architecture and checks

- `audiofiles` validates and streams the input containers and writes corrected
  lossless files while preserving their metadata.
- `application/rips` resolves the album layout, runs verification and reviewed
  repair, and stores restartable jobs and reports.
- `core/verification` and `core/repair/ctdb` own the existing checksum, matching
  and correction algorithms. File verification uses `CTDBResult`; drive passes
  add their Test/Copy identity through `CTDBPassResult`.
- `external` supplies the existing bounded HTTP/cache and offline service adapters.
- The encoding publication journal owns validated replacement and rollback.
- The Qt workflow selects albums, displays results and starts cancellable workers.

The integration suite uses frozen independent CTDB repair records, offline
virtual albums, real WAV/FLAC/ALAC decoding, repeated tags and non-front artwork.
Process-termination tests cover staging, journal registration, partial
replacement, completed replacement and cleanup. No .NET runtime or optical
hardware is required.
