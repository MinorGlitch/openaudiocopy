# Verify and repair saved rips

Open **Tools → Verify Saved Rips…**. Add CUE sheets, or select the WAV/FLAC/ALAC
tracks of a complete album. Verification reads the saved files. It opens no CD
drive and leaves the audio unchanged. The tool opens in its own nonmodal window,
which stays open when the inserted disc changes. Opening it again brings the
existing window forward for the current workspace.

For track files without a CUE, confirm their order, the first track's sector
address and that gaps were appended to the preceding track. File tags cannot
establish the original disc layout. Use a CUE when that information is unknown.
Reorder the list, if needed, before adding the album.

**Verify / resume** checks the selected album. **Verify queued albums** processes
the queue in order. Each album keeps its result when another album fails.
**Work offline** uses cached service responses. Lookup failures, an absent disc,
unconfirmed matches and actual mismatches stay separate results.

## Supported layouts

- Stereo, 44.1 kHz, 16-bit WAV and FLAC with complete CD-sector lengths.
- An audio image and CUE, or a CUE referencing multiple audio files, including
  EAC's noncompliant layout with INDEX 00 in the preceding file.
- Complete, ordered track files with gaps appended to the preceding track.
- Stored first-track pregap audio is preserved. Verification uses the program
  area beginning at INDEX 01 and the existing service-specific boundary rules.

The tool rejects missing files, repeated references to the same file, omitted
interior gaps, synthetic POSTGAPs and incomplete sectors. It never guesses or
inserts silence to make an album fit a database record. It decodes Unicode CUE
sheets strictly. The user can select Western European encoding explicitly.

The CUE must describe the complete audio program. A CUE that omits a data session
cannot reproduce that session's original AccurateRip disc identifier. Saved-rip
verification does not recover a missing mixed-mode/multisession TOC. The tool
does not accept MP3 or other lossy files for disc verification or repair.

AccurateRip checks the stored track alignment. CTDB also uses its existing
bounded comparison-offset search. A match covers only that service's checksum
window. Excluded edge samples and the container's tags lie outside it. A CTDB
comparison offset does not shift the saved audio.

Verification decodes each input file once from beginning to end before accepting
any results. This checks the declared audio length and the FLAC stream's MD5
when present, including images containing several tracks. The decoder reads
stored first-track pregap audio for file validation, but that audio stays
outside the program checksums. Progress includes all decoded audio.

## Reviewed repair

Choose a confirmed CTDB reference and click **Check repair**. This calculates
the proposed corrections and leaves the files unchanged. Review the corrected
stereo-frame count, then choose **Repair and replace** to apply them.

Repair uses the same portable CTDB decoder as repair after extraction. It checks the
complete reference CRC and every supplied recovery-signature lane. Repair decodes
every final WAV/FLAC/ALAC file and compares it with the expected corrected PCM.
It then checks the album again against the same AccurateRip and CTDB responses.

Files keep their names, CUE layout and metadata. Repair keeps WAV chunks outside
the audio data. It keeps FLAC tags, repeated values, artwork and other metadata
blocks, and regenerates STREAMINFO and seek information for the new encoding. It
removes stale FLAC ReplayGain/R128 tags from the album. The ReplayGain workflow
can recalculate them.

Replacement starts only after all files have passed validation. The existing
publication journal keeps temporary originals for rollback and removes them
after completion. Album files must be on one filesystem. Changed inputs or
destinations stop the operation. Cancellation during verification or repair
preparation leaves the originals intact. An interrupted publication can resume
from the saved queue. **Remove** discards an unfinished job safely, or removes
its queue entry after completed cleanup. It never deletes published audio.

The original verification findings stay in the report. A separate repair
section records the reference, corrections and rechecked outputs, with explicit
Prepared/Published status. **Save report…** exports text or JSON. These reports
describe saved files. They are not extraction logs and make no claims about
drive reads, Test & Copy, extraction quality or speed.

## Offline example

With the virtual workspace active, open **Verify Saved Rips…** and choose
**Add virtual rip**. This creates a normal WAV image and CUE containing one
deliberate audio error. Verification and repair use the virtual album's frozen
service responses through the ordinary providers. The example uses no
real-drive caches, settings or live services. The quick test album and the full
12-track album use the same path. The full album takes longer to generate.

## Architecture and checks

- `audiofiles` validates and streams the input containers and writes corrected
  lossless files that keep their metadata.
- `application/rips` resolves the album layout, runs verification and reviewed
  repair, and stores restartable jobs and reports.
- `core/verification` and `core/repair/ctdb` own the existing checksum, matching
  and correction algorithms. File verification uses `CTDBResult`. Drive passes
  add their Test/Copy identity through `CTDBPassResult`.
- `external` supplies the existing bounded HTTP/cache and offline service adapters.
- The encoding publication journal owns validated replacement and rollback.
- The Qt workflow selects albums, displays results and starts cancellable workers.

The integration suite uses frozen independent CTDB repair records, offline
virtual albums, real WAV/FLAC/ALAC decoding, repeated tags and non-front artwork.
Process-termination tests cover staging, journal registration, partial
replacement, completed replacement and cleanup. The suite needs no .NET runtime
and no optical hardware.
