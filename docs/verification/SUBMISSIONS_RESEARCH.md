# AccurateRip and CTDB submission research

Researched on 2026-10-31. The research sent no submission requests, made no
application changes, used no credentials and sent no messages to service
maintainers.

## Outcome

CTDB submission was built on 2026-12-07; [CTDB](CTDB.md#submission) describes it.
It differs from the plan below in two ways the owner chose: one attempt at the
end of the rip with no durable queue or retry, as EAC's plugin does, and a user
ID hashed from the computer's identifiers, as the CUETools client's is. The Send
AccurateRip Results window now explains why OAC cannot submit to AccurateRip.

## Decision

Implement CTDB submission first, with OpenAudioCopy's identity and the existing
portable calculations. CTDB's public client and server define a protocol OAC can
implement. Live acceptance of a new client has not been tested.

OpenAudioCopy does not submit results to AccurateRip. AccurateRip's submission
protocol is private and undocumented, and no public source establishes support
for an independent submitter. On 2025-04-13, its maintainer stated that only EAC
and dBpoweramp can submit. AccurateRip's software list includes clients that
verify but do not submit. General database access does not imply support for a
new submission client.

Sources: [maintainer's submission statement](https://forum.dbpoweramp.com/forum/dbpoweramp/cd-ripper/331574-native-linux-program-that-supports-submitting-to-accuraterip-ctdb-or-similar),
[compatible software](https://accuraterip.com/software.htm),
[AccurateRip access information](https://accuraterip.com/).
The forum statement was available through the search index. Direct retrieval
returned HTTP 403. The research found no newer submission-policy statement.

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

The research inspected these pinned sources:

- CUETools client `f2ec33486c233827c39d782111bbcb657f24a7e9` (2026-09-05).
- Public server `bdb0b28abb3727fccb1294066de090e05fe842aa` (2026-07-29).
- CUETools' CTDB plugin for EAC, in the same client repository. EAC 1.8 bundles
  version 2.2.6 of this plugin.

The client looks up and verifies the disc first, then posts to `submit2.php`.
An explicit `parity needed` response requests a second POST containing repair
data. Existing matching entries receive confirmations aligned to their comparison
offset. New entries and confirmations therefore need distinct handling.

The submission fields include TOC, whole and track CRCs, a legacy parity
sample, a syndrome sample, lookup entry IDs, quality, user ID and optional
drive/album information. The whole CRC is signed decimal. Track CRCs are
hexadecimal. The repair file uses coefficient-major little-endian 16-bit words:
188,160 bytes at eight coefficients, 376,320 bytes at sixteen. It does not contain a playable album. The client sends
it as `application/octet-stream`.

Sources: [client request and response flow](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.CTDB/CUEToolsDB.cs#L310),
[repair-data serialization](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.Parity/Parity2Syndrome.cs#L42).

Each source has its own eligibility rules. The EAC plugin checks album
sequence/coverage and distinguishes test/copy agreement, secure reading and
suspicious positions. Its submission quality differs from the extraction log's
reread-based quality number. In CUETools' default processing path, submission
from existing files requires an AccurateRip confidence of at least two, a
compatible disc identity and no matching CTDB entry. Same-run repair uses a
different path. These are client policies. They do not prove that a saved or
repaired file is an independent optical read.

Sources: [EAC plugin quality mapping](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools.CTDB.EACPlugin/Plugin.cs#L270),
[existing-file submission](https://github.com/gchudov/cuetools.net/blob/f2ec33486c233827c39d782111bbcb657f24a7e9/CUETools/frmCUETools.cs#L1055),
[official database overview](https://cue.tools/wiki/CUETools_Database).

The public server uses `success`, `error` and `parity needed` responses. It rejects
stale lookup IDs, duplicates and unrecognized supplied drive names. It records
user ID, IP, application, drive and quality. Its old application-agent
restriction is commented out. The inspected endpoint/deployment source has no
API-key field and no active client allowlist. The live deployment may differ
from this source. An HTTP 200 alone does not mean the server accepted the
submission.

The duplicate checks do not guarantee exactly-once delivery. There is no request
idempotency key. When the reply to an upload is lost, the client must reconcile
with the server and must not resend blindly. The current source does not
transfer the posted AccurateRip confidence into CTDB's confidence count. Do not present them as interchangeable.

Source: [public submission endpoint](https://github.com/gchudov/db.cue.tools/blob/bdb0b28abb3727fccb1294066de090e05fe842aa/utils/docker/ctdbweb/db.cue.tools/submit2.php).

Open questions for live integration are the accepted cross-platform user-ID and
quality conventions, current retry/rate guidance and handling uncertain replies.
The research found no public registration/key requirement. Use OAC's identity.
Do not copy EAC's or CUETools' identity. The absence of a key requirement does
not guarantee acceptance.

## Changes OAC would need

| Area | Reuse | Missing work |
| --- | --- | --- |
| CTDB | Whole/track CRCs, shifted syndromes, field arithmetic and repair-file layout | Collect even for absent discs; export all lanes; inverse legacy parity transform; retain submission data |
| HTTP | Bounded requests, cancellation and POST support | Provider response handling and upload outcomes; submissions must bypass the response cache |
| Persistence | Existing SQLite/file-ownership patterns | A small durable submission queue, separate from encoder execution |
| UI/demo | Extraction results and closed demo transport | Pending/accepted/rejected/uncertain results; offline submission scenarios |

The current CTDB verifier allocates no syndrome coefficients for an absent disc
and only collects track CRCs when lookup entries request them. Saved
verification results therefore lack the data a later submission needs.

Proposed ownership:

1. Portable calculations prepare source checksums and compact repair data before
   editing, normalization, de-emphasis rendering or lossy encoding. They make no
   HTTP requests.
2. An application service applies source-specific eligibility and freezes one
   contribution per read. Test and Copy must not count as two contributors.
   Repaired output must not become a new independent drive read.
3. A durable queue owns the prepared data and attempt status. Preserve enough
   checksum and boundary state to align CTDB confirmations after a refreshed
   lookup. An offset-zero payload alone is not enough. Do not keep a whole album
   of PCM just to upload a small record. The exact layout of the retained state
   is an implementation task and needs bounded-size tests.
4. Each provider owns serialization, acknowledgements and reconciliation.
   Providers share transport and queue mechanics, and each keeps its own success
   and retry policy. Submission failure must not fail extraction.
5. Show contribution status separately from verification and read results. Ask
   for the user's submission preference, and show in that setting which
   identification OAC sends. Keep virtual contributions entirely inside the demo
   transport.

The first scope covers complete eligible optical reads to CTDB, confirmations,
requested repair-data uploads, persistent retry handling and virtual scenarios.
Contributions from existing lossless rips take a separate eligibility path with
the documented AccurateRip confidence gate. Synthetic, edited, lossy-decoded and
CTDB-repaired audio must not be submitted as new independent optical reads. The
submitter must tell padding outside a provider's required window apart from
missing samples inside it.

Completion requires independent upstream-generated protocol fixtures; byte-order,
offset and mixed-mode cases; strict response validation; cancellation and crash
tests at both POST stages; duplicate/stale-lookup handling; and two independent
reviews with their findings fixed. The runtime stays portable Python and native
code. C# may only generate reference fixtures. Live acceptance needs its own
evidence, separate from offline conformance.
