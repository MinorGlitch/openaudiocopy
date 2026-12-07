# CTDB repair

For existing WAV/FLAC albums and CUE images, use the separate
[saved-rip verification and repair workflow](SAVED_RIPS.md). It reuses the repair
algorithms below and rechecks both AccurateRip and CTDB after repair.

CTDB repair is an action the user starts after a completed full-disc extraction
has an unverified result and an observed candidate repair window. Enable **OAC
Options → Audio Plugins → Offer CTDB repair when possible**, then use **Check CTDB
repair…** in the results window. **Verify Saved Rips** offers repair whatever that
setting is. Select a published reference and review the number of changed stereo
sample frames before choosing **Repair and replace**. The same workflow handles
track files, images, WAV and configured lossless encoders.

There is one final output set, and repair keeps its filenames, folders, tags,
artwork and CUE layout. During extraction, OAC keeps the corrected read stream in
one temporary addressed PCM file, separate from the encoder input files. OAC
removes this file for verified, unavailable, absent, failed or cancelled jobs,
and when no confirmed reference or fully observed candidate window exists. A
completed job with a mismatch or an incomplete offset search can keep the file
while its results window offers repair. Missing boundary samples may rule out
some comparison offsets and still leave the window a repair needs. The
assessment still proves the chosen offset and every corrected sample, and repair
leaves padding outside that window unchanged. Closing the results window
discards the file. The synchronous API exposes the same ownership through
`JobResult.repair_audio` and `discard_repair_audio`.

Repair checks the repaired audio and validates every output through the existing
WAV/encoder pipeline, then replaces the files. It moves each previous file to a
backup in the staging folder before the replacement takes its name. Any ordinary
failure or cancellation moves the group back. After a successful repair, OAC
removes the backups and the working PCM. If the rollback fails, OAC keeps the
staging folder and reports its location. The rollback covers handled failures.
The replacement is not a crash-atomic filesystem transaction. Queued repair
output and its final replacement use the persistent encoding queue's
[restart recovery](../output/ENCODING.md#durable-queue-and-restart-recovery).

## Responsibilities

| Component | Responsibility |
| --- | --- |
| `core/repair/ctdb` | Recovery-record framing, the repair policy (probe lanes, hint sets, offset limits), CRC validation and addressed PCM patches. |
| `native/audio-kernels` | Finite-field equations, bounded error correction, the shifted checksum window and the offset search. |
| `external/ctdb/provider.py` | Download recovery bytes through the shared HTTP/cache service; validate before caching. |
| `outputs/repair_audio.py` | Temporary source ownership, exact coverage, overlapping-read agreement and original PCM hash. |
| `application/repair_prepare.py` | Freeze the reference, source and current output hashes; assess the selected reference. |
| `application/repair_render.py` | Patch bounded blocks and validate the full repair signature and CRC. |
| `application/audio_render.py` | Render addressed PCM through the shared processing, WAV and encoding pipelines inside staging. |
| `outputs/replacement.py` | Guard against changed destinations and replace the output group with rollback. |
| `application/repair_apply.py` | Commit audio, CUE, log and manifest together; remove working files. |
| `ui/workflows/ctdb_repair.py` | Reference selection and explicit replacement through the existing cancellable task boundary. |

Repair opens no drive. No repaired sample counts as a new drive read or a new
Test & Copy observation. The original history, checksums and read results stay
unchanged. Every log file of the extraction gains one separate repair section,
however many reports the log holds. This covers the log in the album folder and
the log in each additional preset's own folder. OAC replaces the repaired files
of every output folder together. `repair.json` records exact word addresses/XOR
corrections, reference hashes, comparison offset and final output digests. Its
[verification records](../architecture/JSON_FORMATS.md#repair) use the shared
AccurateRip and CTDB types and keep the original Test/Copy results. The manifest
keeps the original extraction result and adds a repair result. Repair does not
recheck AccurateRip, and the result says so. The earlier AccurateRip results
still describe the audio as read.

## Validation and limits

Recovery uses GF(2^16) with polynomial `0x1100B` and 11,760 word lanes per block.
The first 16 advertised syndrome planes, or all of them when there are fewer,
allow up to eight erroneous 16-bit words per lane to be corrected without erasure
hints. A modern record can advertise more planes. OAC frames and validates the
whole record, and the decoder uses at most the first 16 planes. Every corrected
sample must be observed and must lie inside the selected CTDB checksum window and
inside the retained source. Padding, HTOA and excluded program edges stay
unchanged.

The comparison offset aligns the audio with a database pressing. It never changes
the drive offset or shifts the output audio. The offset search checks the lookup
signature and informative lanes from both channels before it runs the full
validation. An unknown nonzero offset needs spare error-correction capacity on at
least one informative probe lane. A silent lookup-signature lane does not
establish alignment. When the first informative probe is damaged to its limit,
the search tries the others. If none of them establishes alignment with spare
capacity, automatic offset discovery can stay inconclusive even when a known
offset would allow repair. OAC rejects different corrections that pass every
check as ambiguous. A bounded search can return inconclusive for repetitive or
uninformative audio, and it must never guess a repair.

OAC recomputes the reference CRC and every syndrome lane from the patched PCM,
and an accepted repair must satisfy all of them. Malformed recovery data, missing
samples inside the candidate repair window, excessive damage, a changed temporary
source, changed outputs, encoder failures or unresolved offsets prevent
publication. When overlapping source reads disagree, repair becomes unavailable.
OAC does not pick one of the reads.

Live lookup responses give recovery URLs on `http://p.cuetools.net`. The adapter
explicitly allows this official host and the HTTPS lookup host. It rejects other
hosts, credentials, unexpected ports, fragments and redirects. The recovery
record must match its lookup signature, and the final audio must pass the full
CRC/signature validation. Repair submits and uploads nothing.

## References and validation

[Fixture coverage](../../tests/fixtures/ctdb/repair/README.md) covers full recovery
matrices at seven offsets. Portable tests also cover exact repaired PCM,
capacity and over-capacity damage, silent channels, intermittent audio,
malformed records, live parity URL conventions, source/output changes, rollback,
cancellation, FLAC/WAV output, repeated tags, gaps, HTOA, CUE and UI shutdown.

The lifecycle was checked against
[CUETools' verify/repair/encode flow](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.Processor/CUESheet.cs)
and [Whipper's temporary WAV lifecycle](https://github.com/whipper-team/whipper/blob/master/whipper/program/cdparanoia.py).
CUETools writes repair output to a path separate from its input. OpenAudioCopy
requires an explicit replacement action and keeps the originals temporarily for
rollback. Physical-media validation is still deferred.

On 2026-10-27, 1,637 tests passed on macOS and Linux. Ruff, formatting and
Pyrefly passed. A clean installed-wheel environment verified repair against
frozen recovery data without .NET. Two independent verifier agents added 41
checks. They found problems in the offset search for silent or sparse audio and
in the performance and cancellation of CRC validation. Those findings were
corrected and rechecked. A final targeted run passed all 18 affected core,
application and UI regressions. Native Windows execution and physical-media
validation were not performed.

Boundary-coverage regressions on macOS and Linux use a −47-frame correction with
silence padding for both track and image output. Overall verification stays
Incomplete, but the observed candidate window lets repair fix and fully validate
all five damaged frames. The resulting PCM equals the independently expected
corrected audio, including the unchanged boundary padding. When a larger missing
region leaves no complete candidate window, OAC still discards the source.

## Suspicious positions as hints

Repair receives the Copy pass's `suspicious_ranges`, corrected for the read
offset and clipped to the track's requested audio and the CTDB program extent.
It tries ordinary decoding first, then decoding with those ranges as erasure
positions. Each attempt gets full parity/CRC validation. Repair never trims an
interval to fit the parity budget.

Known locations increase the usable correction capacity. A hint range may be
broader than the actual damage and exceed the repair capacity. The hints supply
no replacement PCM. They never allow changes outside the verified window and
never relax CRC/parity validation. Repair ignores Test-pass ranges.
