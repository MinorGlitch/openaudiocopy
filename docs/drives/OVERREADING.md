# Disc-edge overreading

Enable **Drive Options → Offset / Speed → Overread into Lead-In and Lead-Out**
to let OAC read the edge samples that the configured read correction needs. The
box is saved for each drive, and Detect Read Features sets it when it can test
the drive's edge reads (see [drive detection](DETECTION.md)). The user can type
into both offset fields. A typed read offset is saved as the drive's own. With
**Use combined read/write sample offset correction**, reads use the combined
value, and writing with that drive adds no separate write offset. Positive
corrections can need samples beyond the final audio lead-out; negative corrections
can need samples before LBA 0. Track, image, range, index, catalog, Test and Copy
reads share this policy. Gap-silence measurements and corrected gap and range
audition use the same bounded reader.

## Architecture

- `core/layout/edges.py` defines permissible extensions of known audio regions.
  Only the first physical audio region can extend backwards, and only a final
  audio track ending at the disc's final lead-out can extend forwards. This
  setting never makes unknown pregaps, data tracks or inter-session space
  readable. Already known negative INDEX 00 audio is read with READ CD MSF
  and keeps the ordinary known-audio bounds. Requests extend at most 75 sectors
  beyond either edge and never below LBA −150. These limits bound resource use
  and make no claim about a drive's capability.
- `core/extraction/edges.py` probes only the needed edge sectors, from the known
  boundary outwards. A transient read error or timeout gets up to three attempts.
  Unsupported commands stop that edge's probe. Each pass records readable,
  unsupported or inconclusive results, the requested range and the successfully
  read extent. Observations apply only to the current medium and request.
- OAC discards probe audio. `BoundaryReader` gives the existing sequential or
  secure reader access to the successfully probed contiguous extent. Offset
  correction, C2 normalization, cache handling, acquisition identity,
  rereading, checksums and output processing stay in their existing layers.
  A successful probe does not establish independent read agreement.
- Ordinary `read()` reads only known audio. Optional `read_edge()` and
  `read_edge_audio()` interfaces make the widened native access explicit. The
  hardware session applies its normal owner, media-generation, transfer-length
  and acquisition checks. Cache displacement still reads only known program
  audio, even when its target is an edge sector.
- For unavailable samples, OAC applies the selected missing-sample policy: fail,
  or insert silence with incomplete source coverage. OAC uses partial extensions
  that it read successfully. It never turns permission failures, media changes,
  cancellation or malformed transfers into silent padding. If an edge becomes
  unreadable after probing, the selected reader treats it like any other
  unreadable audio.

The extraction log's existing EAC field reports only whether overreading was
selected. Each pass in `manifest.json` holds the detailed edge observations.
Missing-source reporting and checksum eligibility use the PCM blocks actually
read or padded. OAC never infers source coverage from zero-valued audio.

## Native transports

Linux uses READ CD through SG_IO, and READ CD MSF for positions before zero.
Windows uses the existing optional command
handle and a shared bounded SCSI pass-through transport, which gap position
retrieval also uses. Buffered Windows transfers stay below 16 KiB, at most six
audio/C2 sectors, and below the adapter's maximum transfer size and page limit.
The adapter aligns the data buffer and requests an audio length of exactly
sectors × selected stride. Ordinary Windows reads keep using the class driver's
RAW_READ path.

macOS uses DKIOCCDREAD. Apple's published implementation divides the selected-area
byte offset into a UInt32 LBA without a media-capacity clamp on this path. The
adapter encodes negative LBAs as `(lba & 0xffffffff) * stride`. Wrapping the byte
offset would address the wrong sector. The stride includes C2 when requested. This
path cannot address a sector by MSF, so a drive that rejects negative LBAs reads
nothing before zero through it; the direct SCSI path sends READ CD MSF there, as
Linux and the Windows pass-through do. All three adapters split at zero and
validate complete transfers.

Each drive reads audio with its chosen read command. Linux and the macOS direct
SCSI path send every command; macOS cannot send Density's mode change, so it
refuses Density. Windows reads the default READ CD through RAW_READ and every
other command through the pass-through handle. The macOS DKIOCCDREAD path can
only describe READ CD, so it reads with MMC 1 to 4 and refuses the rest. Edge
reads fall back between READ CD and READ CD MSF on every path that sends its own
commands, and a drive remembers the form that worked until its command changes.

Tests exercise these native command and lifetime rules with emulated OS APIs.
Actual drive support, firmware behavior and USB bridge compatibility still need
physical validation. Probes read individual edge sectors. If some firmware
requires a command that straddles the program boundary, supporting it would need
physical testing and separate handling. See
[the EAC and upstream references](OVERREADING_REFERENCE.md).

## Offline virtual workspace

The scenario selector includes:

- **Lead-in recovery · −47 sample correction**
- **Lead-out recovery · +47 sample correction**
- **Unavailable lead-in · −47 sample correction**
- **Unavailable lead-out · +47 sample correction**

Each represents an authored drive shift and has its own isolated drive identity.
The virtual workspace starts with the matching correction saved, and a manual
choice the user makes later replaces it. Enable overreading in Drive Options to
exercise it. Use an image including the first pregap, a range starting at LBA 0,
or Test Gaps On Silence to reach the lead-in. Ordinary first-track extraction
starts after the demo album's four-second pregap and does not need the lead-in.
The last track exercises the lead-out. On the mixed-mode album the preceding
session's lead-out stays a boundary, and OAC does not treat it as the disc edge.

The virtual drive generates PCM on demand and applies the drive shift only to
reads. The frozen AccurateRip and CTDB records still describe the unshifted,
undamaged album. No synthetic request leaves the closed virtual service transport.
Independent literal-PCM fixtures also check non-silent edge samples, both
correction signs, corrections crossing sectors, partial availability,
cancellation, and secure Test & Copy through all four output layouts.
