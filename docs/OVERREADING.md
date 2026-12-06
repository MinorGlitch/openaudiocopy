# Disc-edge overreading

Enable **Drive Options → Offset / Speed → Overread into Lead-In and Lead-Out**
to attempt the edge samples needed by the configured read correction. The box
is saved for each drive, and Detect Read Features sets it when it can test the
drive's edge reads (see [drive detection](DRIVE_DETECTION.md)). Both offset
fields can be typed: a typed read offset is saved as the drive's own, and with
**Use combined read/write sample offset correction** reads use the combined
value while writing with that drive adds no separate write offset. Positive
corrections can need samples beyond the final audio lead-out; negative corrections
can need samples before LBA 0. Track, image, range, index, catalog, Test and Copy
reads share this policy. Gap-silence measurements and corrected gap/range audition
use the same bounded reader.

## Architecture

- `core/layout/edges.py` defines permissible extensions of known audio regions.
  Only the first physical audio region can extend backwards, and only a final
  audio track ending at the disc's final lead-out can extend forwards. Unknown
  pregaps, data tracks and inter-session space are never made readable by this
  setting. Already known negative INDEX 00 audio uses the signed native command
  while retaining ordinary known-audio bounds. Requests extend at most 75 sectors beyond either edge and never below
  LBA −150. These are resource limits, not claims about a drive's capability.
- `core/extraction/edges.py` probes only the needed edge sectors, from the known
  boundary outwards. A transient read error or timeout gets up to three attempts.
  Unsupported commands stop that edge's probe. Each pass records readable,
  unsupported or inconclusive results, the requested range and the successfully
  read extent. Observations are specific to the current medium and request, not
  a permanent assertion about all discs on that drive.
- Probe audio is discarded. `BoundaryReader` exposes the successfully probed
  contiguous extent to the existing sequential or secure reader. Offset
  correction, C2 normalization, cache handling, acquisition identity,
  rereading, checksums and output processing remain in their existing layers.
  A successful probe does not establish independent read agreement.
- Ordinary `read()` remains confined to known audio. Optional `read_edge()` and
  `read_edge_audio()` interfaces make the widened native access explicit. The
  hardware session applies its normal owner, media-generation, transfer-length
  and acquisition checks. Cache displacement still reads only known program
  audio, even when its target is an edge sector.
- Unavailable samples retain the selected missing-sample policy: fail, or insert
  silence with incomplete source coverage. Successfully read partial extensions
  remain usable. Permission failures, media changes, cancellation and malformed
  transfers are not converted into silent padding. If an edge becomes unreadable
  after probing, the selected reader treats it like any other unreadable audio.

The extraction log's existing EAC field reports whether overreading was selected.
It is not a drive-capability claim. Detailed edge observations are in each pass of
`manifest.json`; missing-source reporting and checksum eligibility use the actual
observed/padded PCM blocks. No source coverage is inferred from zero-valued audio.

## Native transports

Linux uses READ CD through SG_IO. Windows uses the existing optional command
handle and a shared bounded SCSI pass-through transport, also used by gap position
retrieval. Buffered Windows transfers stay below 16 KiB (at most six audio/C2
sectors) and below the adapter's maximum transfer size and page limit. The data
buffer is aligned; the requested audio length is exactly sectors × selected
stride. Ordinary Windows reads retain the class driver's RAW_READ path.

macOS uses DKIOCCDREAD. Apple's published implementation divides the selected-area
byte offset into a UInt32 LBA without a media-capacity clamp on this path. Negative
LBAs are encoded as `(lba & 0xffffffff) * stride`; wrapping the byte offset instead
would address the wrong sector. The stride includes C2 when requested. All three
adapters split at the negative-to-zero wrap and validate complete transfers.

These native command and lifetime rules have been exercised with emulated OS
APIs. Actual drive support, firmware behavior and USB bridge compatibility still
need physical validation. Probes currently use individual edge sectors; a
firmware-specific requirement for a command straddling the program boundary
would need physical testing and separate handling. See
[the EAC and upstream references](OVERREADING_REFERENCE.md).

## Offline virtual workspace

The scenario selector includes:

- **Lead-in recovery · −47 sample correction**
- **Lead-out recovery · +47 sample correction**
- **Unavailable lead-in · −47 sample correction**
- **Unavailable lead-out · +47 sample correction**

Each represents an authored drive shift and has its own isolated drive identity.
Its matching correction is initially saved in the virtual workspace; a user's
subsequent manual choice is respected. Enable overreading in Drive Options to
exercise it. Use an image including the first pregap, a range starting at LBA 0,
or Test Gaps On Silence to reach the lead-in. Ordinary first-track extraction
starts after the demo album's four-second pregap and does not need the lead-in.
The last track exercises the lead-out. On the mixed-mode album the preceding
session's lead-out remains a boundary; it is not treated as the disc edge.

PCM is generated on demand. The drive shift is applied only to reads; the frozen
AccurateRip and CTDB records continue to describe the unshifted, undamaged album.
No synthetic request leaves the closed virtual service transport. Independent
literal-PCM fixtures additionally check non-silent edge samples, both correction
signs, corrections crossing sectors, partial availability, cancellation, and
secure Test & Copy through all four output layouts.
