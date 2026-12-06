# CTDB repair

For existing WAV/FLAC albums and CUE images, use the separate
[saved-rip verification and repair workflow](SAVED_RIPS.md). It reuses the repair
algorithms below and rechecks both AccurateRip and CTDB after repair.

CTDB repair is an explicit action after a completed full-disc extraction has
an unverified result and an observed candidate repair window. Enable **OAC
Options → Audio Plugins → Offer CTDB repair when possible**, then use **Check CTDB
repair…** in the results window. **Verify Saved Rips** offers repair whatever that
setting is. Select a published reference and review the
number of changed stereo sample frames before choosing **Repair and replace**.
The same workflow serves track files, images, WAV and configured lossless encoders.

There is one final output set. Repair preserves its filenames, folders, tags,
artwork and CUE layout. During extraction, one addressed PCM file temporarily
retains the corrected read stream independently of encoder input files. It is
removed for verified, unavailable, absent, failed or cancelled jobs, and when no
confirmed reference or fully observed candidate window is available. A completed
job with a mismatch or incomplete offset search can retain it while its results
window offers repair. Missing boundary samples may exclude some comparison offsets
without excluding the window needed by a repair. Assessment still proves the
chosen offset and every corrected sample; padding outside that window is preserved.
Closing that window discards it. The synchronous API exposes the same ownership
through `JobResult.repair_audio` and `discard_repair_audio`.

A successful repair replaces the files after checking the repaired audio and
validating every output through the existing WAV/encoder pipeline. Each
previous file is moved to a backup in the staging folder before its
replacement takes its name. Any ordinary failure or cancellation moves the
group back. Successful completion removes the backups and the working PCM. A rollback failure preserves the staging folder and reports its
location. This is rollback for handled failures, not a crash-atomic filesystem
transaction. Queued repair output and its final replacement use the persistent
encoding queue's [restart recovery](ENCODING.md#durable-queue-and-restart-recovery).

## Responsibilities

| Component | Responsibility |
| --- | --- |
| `core/repair/ctdb` | Recovery-record framing, finite-field equations, bounded error correction, offset search, CRC validation and addressed PCM patches. |
| `external/ctdb/provider.py` | Download recovery bytes through the shared HTTP/cache service; validate before caching. |
| `outputs/repair_audio.py` | Temporary source ownership, exact coverage, overlapping-read agreement and original PCM hash. |
| `application/repair_prepare.py` | Freeze the reference, source and current output hashes; assess the selected reference. |
| `application/repair_render.py` | Patch bounded blocks and validate the full repair signature and CRC. |
| `application/audio_render.py` | Render addressed PCM through the shared processing, WAV and encoding pipelines inside staging. |
| `outputs/replacement.py` | Guard against changed destinations and replace the output group with rollback. |
| `application/repair_apply.py` | Commit audio, CUE, log and manifest together; remove working files. |
| `ui/workflows/ctdb_repair.py` | Reference selection and explicit replacement through the existing cancellable task boundary. |

No drive is opened during repair. No repaired sample counts as a new drive read
or a new Test & Copy observation. The original history, checksums and read
results remain unchanged. Every log file of the extraction, in the album
folder and in any additional preset's own folder, gains one separate repair
section, however many reports it holds; the repaired files of every output
folder are replaced together;
`repair.json` records exact word addresses/XOR corrections, reference hashes,
comparison offset and final output digests. Its
[verification records](JSON_FORMATS.md#repair) use the shared AccurateRip and CTDB
types, with original Test/Copy results preserved. The manifest retains the original
extraction result and adds a repair result. AccurateRip is explicitly not
rechecked after repair; previous AccurateRip results still describe the read audio.

## Validation and limits

Recovery uses GF(2^16), polynomial `0x1100B`, with 11,760 word lanes per block.
The first up to 16 advertised syndrome planes permit up to eight erroneous
16-bit words per lane without erasure hints. Modern records advertising more planes are framed and
validated in full; this decoder uses at most the first 16. All corrected samples
must be observed, inside the selected CTDB checksum window and inside the
retained source. Padding, HTOA and excluded program edges stay unchanged.

The comparison offset is an alignment against a database pressing. It never
changes the drive offset or shifts the output audio. Offset search checks the
lookup signature and informative lanes from both channels before running the
full validation. Unknown nonzero offsets require spare error-correction capacity
on at least one informative probe lane; a silent lookup-signature lane does not
establish alignment. Other informative probes are tried when the first is
damaged to its limit. If none establishes alignment with spare capacity,
automatic offset discovery can remain inconclusive even when a known offset
would allow repair. Different corrections that pass every check are
rejected as ambiguous. A bounded search can return inconclusive for repetitive
or uninformative audio; it must not guess a repair.

Every accepted repair must satisfy the reference CRC and every syndrome lane
when recomputed from the patched PCM. Malformed recovery data, missing samples
inside the candidate repair window, excessive damage, changed temporary source,
changed outputs, encoder failures or
unresolved offsets prevent publication. Overlapping source reads that disagree
make repair unavailable instead of silently choosing one read.

Live lookup responses publish recovery URLs on `http://p.cuetools.net`. The
adapter permits this official host explicitly as well as the HTTPS lookup host.
Other hosts, credentials, unexpected ports, fragments and redirects are rejected.
The recovery record must match its lookup signature and the final audio must
satisfy the full CRC/signature validation. No submission or upload is performed.

## References and validation

[Fixture coverage](../tests/fixtures/ctdb/repair/README.md) covers full recovery
matrices at seven offsets. Portable tests additionally cover exact repaired PCM,
capacity and over-capacity damage, silent channels, intermittent audio,
malformed records, live parity URL conventions, source/output changes, rollback,
cancellation, FLAC/WAV output, repeated tags, gaps, HTOA, CUE and UI shutdown.

The lifecycle was checked against
[CUETools' verify/repair/encode flow](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.Processor/CUESheet.cs)
and [Whipper's temporary WAV lifecycle](https://github.com/whipper-team/whipper/blob/master/whipper/program/cdparanoia.py).
CUETools uses separate input/output paths for repair; OpenAudioCopy instead
requires an explicit replacement action and retains originals temporarily for
rollback. Physical-media validation remains deferred.

Validation on 2026-10-27: 1,637 tests passed on macOS and Linux. Ruff, formatting
and Pyrefly passed. A clean installed-wheel environment verified repair against
frozen recovery data without .NET. Two independent verifier agents
added 41 checks. Their silent/sparse-audio offset-search and CRC validation
performance/cancellation findings were corrected and rechecked. A final targeted
run passed all 18 affected core, application and UI regressions. Native Windows
execution and physical-media validation were not performed.

Boundary-coverage regressions on macOS and Linux use a −47-frame correction with
silence padding for both track and image output. Overall verification remains
Incomplete, but the observed candidate window permits all five damaged frames to
be repaired and fully validated. The resulting PCM equals the independently
expected corrected audio, including the unchanged boundary padding. A larger
missing region that leaves no complete candidate window still discards the source.

## Suspicious positions as hints

Repair receives the Copy pass's `suspicious_ranges`, corrected for the read
offset and clipped to the track's requested audio and the CTDB program extent.
It tries ordinary decoding first, then decoding with those ranges as erasure
positions, with full parity/CRC validation each time. No interval is trimmed to
fit the parity budget.

These hints increase the usable correction capacity when locations are known.
They may be broader than the actual damage and exceed repair capacity. They do
not provide replacement PCM, authorize changes outside the verified window or
relax CRC/parity validation. Test-pass ranges are not used.
