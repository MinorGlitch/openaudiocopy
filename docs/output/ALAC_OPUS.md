# ALAC and Opus

ALAC (`.m4a`) and Opus (`.opus`) are native output presets. Add either in
**Compression Options → Output Presets → Add preset**. Each uses a bundled
executable; **Browse** selects an alternative refalac or opusenc executable.
OAC records the selected executable's version and hash before encoding and
checks them again when a queued task runs.

ALAC is lossless. Opus is lossy, with variable, constrained-variable or constant
bitrate, 6 to 510 kbps, and encoding complexity 0 to 10. The default is 160 kbps
VBR, complexity 10. Both use the same extraction, conversion, splitting,
encoding queue, cancellation and restart paths as the other presets. Multiple
presets consume the same source PCM. Audio-file tools and playback accept both; the editor saves changed audio
as WAV, FLAC or ALAC to avoid a second lossy encoding by default.

## Executables and containers

- `vendor/alac-runtime` builds upstream **refalac 3.07** at commit
  `db75653e610ca41e239b4259ea667bd90e648440`, including the open Apple ALAC codec.
  It encodes and decodes M4A without Apple's proprietary Windows components.
- `vendor/opus-runtime` builds upstream **opusenc / opusdec 0.2**, using
  libopus 1.6.1, libopusenc 0.3, opusfile 0.12 and libogg 1.3.6. The build
  disables network input and optional FLAC input; OAC supplies local, validated
  PCM.

Source archives are checksum-pinned and included in each runtime project. The
executables and their license notices are packaged like FLAC and LAME. No FFmpeg
package was added. The three-platform build matrix builds these tools on the
target OS; building on one OS does not establish that another build ran.

Codec adapters only own arguments, executable identity and output checks.
`core/models/formats.py` owns extensions and file-tool capabilities.
`audiofiles` owns container parsing, decoding and tag updates. The queue keeps
its publication, source-lifetime and recovery responsibilities.

## Audio checks

ALAC output must decode to exactly the source's stereo 16-bit, 44.1 kHz PCM.
The reader validates media extents and sample tables before decoding. It accepts
a single full-length edit-list entry that does not change the timeline, but
rejects trimmed/delayed timelines and fragmented or multi-track M4A files.
An `.m4a` suffix alone does not establish ALAC, and the reader rejects AAC
input.

Opus stores packet timing at 48 kHz. Output checks validate Ogg page checksums,
packet continuity, playable length, preskip and final padding. Decoding returns
the core's 44.1 kHz stereo PCM; validation records state which rate applies to
encoded delay/padding. Lossy validation never claims PCM identity with the input.
Addressed reads decode with the same preroll and resampler history as a full
read, then select the requested frames. Chained, multiplexed or multichannel
Opus streams and cropped initial timelines are not supported.

ALAC saved rips can use AccurateRip and CTDB verification and reviewed repair.
Repair reuses the saved-rip publication path, validates corrected PCM, keeps
native metadata and removes stale loudness tags. Opus cannot supply a
lossless disc-verification or repair source.

## Tags, artwork and loudness

Both containers preserve repeated text values. ALAC uses standard M4A atoms for
common fields and iTunes freeform fields for other text. Numbering has native
integer fields; text that cannot round-trip through an integer, such as `02`,
also retains its exact spelling in a freeform field.

M4A's ordinary `covr` atom supports front JPEG/PNG covers without role or
description. OAC stores other picture roles, descriptions and original BMP
bytes in freeform `METADATA_BLOCK_PICTURE` fields, alongside a compatible front
cover in `covr`. Other players may ignore those additional picture fields.
Opus uses the standard Vorbis `METADATA_BLOCK_PICTURE` representation. Both
share the same bounded picture and repeated-comment handling. Batch preparation
counts prepared metadata before publication; container edits verify unchanged
compressed audio packets afterward.

ALAC uses ordinary ReplayGain tags. Opus uses RFC 7845 `R128_TRACK_GAIN` and
`R128_ALBUM_GAIN`, signed Q7.8 values targeting −23 LUFS. Playback converts that
reference to OAC's −18 LUFS target. The decoder applies Opus header gain once,
including when ReplayGain is off. Opus has no standard peak tag; when
no trustworthy peak is available, clipping prevention allows attenuation but
caps extra amplification at unity. Output scans measure decoded output, and
album results wait for every selected member using the normal queue workflow.

CUE sheets reference the actual `.m4a` / `.opus` filenames using `WAVE`, the
usual convention for decoded audio. OAC can reimport them. Support in other CUE
readers depends on their codec support.

## Validation

`tests/audio_codecs` covers installed executables, exact ALAC PCM, Opus packet
boundaries and duration, addressed decoding, independent Apple/FFmpeg-generated
fixtures, malformed containers, cancellation, repeated tags/artwork, ReplayGain,
typed settings, virtual extraction, CUE splitting, conversion, crash recovery,
and ALAC saved-rip repair. Fixture-generation tools are not runtime dependencies.
The package and frozen-app smoke checks exercise both encoders offline.

References:

- [refalac source](https://github.com/nu774/qaac/tree/db75653e610ca41e239b4259ea667bd90e648440)
- [Opus distributions](https://opus-codec.org/downloads/)
- [RFC 7845: Ogg Opus timing and gain](https://www.rfc-editor.org/rfc/rfc7845.html)
- [Apple ALAC configuration](https://github.com/macosforge/alac/blob/master/ALACMagicCookieDescription.txt)
