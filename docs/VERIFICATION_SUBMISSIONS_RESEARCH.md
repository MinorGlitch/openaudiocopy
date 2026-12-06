# AccurateRip and CTDB submission research

Researched 2026-10-31. Research only: no submission requests, application
changes, credentials, or service-maintainer messages.

## Decision

Implement CTDB submission first, using OpenAudioCopy's identity and the existing
portable calculations. Its public client and server provide an implementable
protocol. Live acceptance of a new client has not been tested.

OpenAudioCopy does not submit results to AccurateRip. AccurateRip's submission
protocol is private and undocumented, and public support for an independent
submitter is not established. On 2025-04-13, its maintainer stated that only EAC
and dBpoweramp can submit. The software list includes clients that can verify
without submitting. General database access is not the same as support for a new
submission client.

Sources: [maintainer's submission statement](https://forum.dbpoweramp.com/forum/dbpoweramp/cd-ripper/331574-native-linux-program-that-supports-submitting-to-accuraterip-ctdb-or-similar),
[compatible software](https://accuraterip.com/software.htm),
[AccurateRip access information](https://accuraterip.com/).
The forum statement was available through the search index; direct retrieval
returned HTTP 403. No newer submission-policy statement was established.

## AccurateRip

OpenAudioCopy uses only AccurateRip's public lookup side. It requests the disc's
`dBAR-….bin` record, named from the TOC-derived disc identity, and compares the
v1 and v2 track checksums and confidence counts with its own reads. The same
records and the published drive-offset list support read offset detection. See
[online verification](ONLINE_VERIFICATION.md).

Live AccurateRip submission would first need the service to support an
independent client: OAC's honest application identity, eligible read sources and
offset configuration, a documented endpoint and acknowledgement, and duplicate,
retry and import behavior. Reproducing EAC's identity would not answer those
questions. Until the service documents a protocol and accepts OAC, there is no
AccurateRip submission work to do.

## CTDB: upstream behavior

Pinned sources inspected:

- CUETools client `f2ec33486c233827c39d782111bbcb657f24a7e9` (2026-09-05).
- Public server `bdb0b28abb3727fccb1294066de090e05fe842aa` (2026-07-29).
- CUETools' CTDB plugin for EAC, in the same client repository. EAC 1.8 bundles
  version 2.2.6 of this plugin.

The client looks up and verifies the disc first, then posts to `submit2.php`.
An explicit `parity needed` response requests a second POST containing repair
data. Existing matching entries receive confirmations aligned to their comparison
offset. New entries and confirmations therefore need distinct handling.

Fields include TOC, whole and track CRCs, a legacy parity sample, a syndrome
sample, lookup entry IDs, quality, user ID and optional drive/album information.
Whole CRC is signed decimal; track CRCs are hexadecimal. The repair file uses
coefficient-major little-endian 16-bit words: 188,160 bytes at eight coefficients,
376,320 bytes at sixteen. It does not contain a playable album. The client sends
it as `application/octet-stream`.

Sources: [client request and response flow](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.CTDB/CUEToolsDB.cs#L310),
[repair-data serialization](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.Parity/Parity2Syndrome.cs#L42).

Eligibility is source-specific. The EAC plugin checks album sequence/coverage
and distinguishes test/copy agreement, secure reading and suspicious positions.
Its submission quality is not the extraction log's reread-based quality number.
CUETools' existing-file path requires AccurateRip confidence at least two,
compatible disc identity and no matching CTDB entry, in the default processing
path. Same-run repair uses a different path. These are client policies, not proof
that any saved or repaired file constitutes an independent optical read.

Sources: [EAC plugin quality mapping](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.CTDB.EACPlugin/Plugin.cs#L270),
[existing-file submission](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools/frmCUETools.cs#L1055),
[official database overview](https://cue.tools/wiki/CUETools_Database).

The public server uses `success`, `error` and `parity needed` responses. It rejects
stale lookup IDs, duplicates and unrecognized supplied drive names. It records
user ID, IP, application, drive and quality. Its old application-agent restriction
is commented out; no API-key field or active client allowlist was found in the
inspected endpoint/deployment source. This does not prove the live deployment is
identical. An HTTP 200 alone is not acceptance.

Duplicate checks are not an exactly-once delivery guarantee. There is no request
idempotency key. A lost reply after upload needs reconciliation, not blind replay.
The current source does not transfer the posted AccurateRip confidence into CTDB's
confidence count. Do not present them as interchangeable.

Source: [public submission endpoint](https://github.com/gchudov/db.cue.tools/blob/bdb0b28abb3727fccb1294066de090e05fe842aa/utils/docker/ctdbweb/db.cue.tools/submit2.php).

Open questions for live integration are the accepted cross-platform user-ID and
quality conventions, current retry/rate guidance and handling uncertain replies.
No public registration/key requirement was found. Use OAC identity; do not copy
EAC's or CUETools' identity or infer that no key guarantees acceptance.

## Changes OAC would need

| Area | Reuse | Missing work |
| --- | --- | --- |
| CTDB | Whole/track CRCs, shifted syndromes, field arithmetic and repair-file layout | Collect even for absent discs; export all lanes; inverse legacy parity transform; retain submission data |
| HTTP | Bounded requests, cancellation and POST support | Provider response handling and upload outcomes; submissions must bypass the response cache |
| Persistence | Existing SQLite/file-ownership patterns | A small durable submission queue, separate from encoder execution |
| UI/demo | Extraction results and closed demo transport | Pending/accepted/rejected/uncertain results; offline submission scenarios |

The current CTDB verifier allocates no syndrome coefficients for an absent disc
and only collects track CRCs when lookup entries request them. Saved verification
results are consequently insufficient for later submission.

Proposed ownership:

1. Portable calculations prepare source checksums and compact repair data before
   editing, normalization, de-emphasis rendering or lossy encoding. They perform
   no HTTP operations.
2. An application service applies source-specific eligibility and freezes one
   contribution per read. Test and Copy must not count as two contributors;
   repaired output must not become a new independent drive read.
3. A durable queue owns the prepared data and attempt status. Preserve enough
   checksum and boundary state to align CTDB confirmations after refreshed lookup;
   an offset-zero payload alone is insufficient. Avoid retaining an entire album
   of PCM merely to upload a small record. Exact retained-state layout is an
   implementation task and needs bounded-size tests.
4. Each provider owns serialization, acknowledgements and reconciliation. Share
   transport and queue mechanics without forcing different protocols into one
   generic success/retry policy. Submission failure must not fail extraction.
5. Show contribution status separately from verification and read results. Obtain
   the user's submission preference; disclose transmitted identification in that
   setting. Keep virtual contributions entirely inside the demo transport.

First scope: complete eligible optical reads to CTDB, confirmations, requested
repair-data uploads, persistent retry handling and virtual scenarios. Existing
lossless-rip contribution is a separate eligibility path using the documented
AccurateRip confidence gate. Synthetic, edited, lossy-decoded and CTDB-repaired
audio must not be submitted as new independent optical reads. Padding outside a
provider's required window must be distinguished from missing samples inside it.

Before completion: independent upstream-generated protocol fixtures; byte-order,
offset and mixed-mode cases; strict response validation; cancellation and crash
tests at both POST stages; duplicate/stale-lookup handling; and two independent
reviews with their findings fixed. Runtime remains portable Python/native code;
C# may generate reference fixtures only. Live acceptance remains a separate claim
from offline conformance.
