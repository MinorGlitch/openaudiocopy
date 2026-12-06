# Attribution behind the About window

OpenAudioCopy is a cross-platform reimplementation of Exact Audio Copy, created
by Andre Wiethoff. EAC's interface, workflows and extraction behavior are the
project's starting point. The About page credits EAC's original design and
engineering prominently.

The window's text is in
[`about_content.py`](../src/openaudiocopy/ui/workflows/about_content.py).
This document lists the sources behind the credits so maintainers can update
them as the implementation changes.

## Algorithm and workflow references

| Project | Contribution | Sources |
| --- | --- | --- |
| Exact Audio Copy / Andre Wiethoff | Interface, workflows, extraction algorithms, formats and reporting behavior | [UI](ui/REFERENCE.md), [secure extraction](extraction/SECURE_EXTRACTION.md), [layout](extraction/DISC_LAYOUT.md), [logs](extraction/EXTRACTION_LOGS.md) |
| cdparanoia / libcdio-paranoia | Cache experiments: seek-time discrimination of cached reads and the effect of speed on cache behavior | [Cache handling](drives/CACHE_READING.md), [drive detection](drives/DETECTION.md) |
| libcdio | Optical-drive access, Windows raw-read comparisons and C2 framing | [Hardware](architecture/HARDWARE.md), [drive detection](drives/DETECTION.md) |
| CUETools / CUERipper | AccurateRip, CTDB signatures and repair, Windows transport and Test & Copy | [Checksums](verification/EAC_CHECKSUMS.md), [CTDB](verification/CTDB.md), [repair](verification/CTDB_REPAIR.md), [hardware](architecture/HARDWARE.md), [Test & Copy](extraction/TEST_COPY.md) |
| cdrdao | Raw subchannel-Q packing, CRC and relative-position timing | [Disc layout](extraction/DISC_LAYOUT.md) |
| SoX | CD 50/15 µs filter response and independent de-emphasis sample reference | [Pre-emphasis](extraction/PRE_EMPHASIS.md) |
| Whipper | Test/Copy checksum separation and temporary-audio lifecycle | [Test & Copy](extraction/TEST_COPY.md), [CTDB repair](verification/CTDB_REPAIR.md) |
| Python Audio Tools | AccurateRip review reference for accepting a calculated checksum of zero | [Matching implementation referenced during review](https://github.com/tuffy/python-audio-tools/blob/de55488dc982e3f6375cde2d0c2ea6aad1b1c31c/audiotools/accuraterip.py#L111-L140); native matching policy in [checksums](verification/EAC_CHECKSUMS.md) |

These credits describe influence and comparison. They do not claim that
OpenAudioCopy embeds every referenced implementation or makes identical recovery
decisions.

## Testing tools

- **libdiscid / python-discid:** published MusicBrainz disc-ID cases, recorded
  in [metadata validation](metadata/METADATA.md).
- **puddly/eac_logsigner:** independent checksum comparisons, recorded in
  [log checksum checks](extraction/EXTRACTION_LOGS.md).
- **Nirzak/eac-logchecker:** captured EAC logs with original checksums. Source
  details and the retained upstream license are in the
  [checksum test files](../tests/outputs/fixtures/log_checksum/README.md).

## Components and services

The About window also credits Python, Qt for Python, the bundled reference FLAC
tools, and boykopovar's SQL CE reader.

The bundled encoders and native code use these upstream projects, each with
its licence installed beside it:

- LAME (LGPL) and mpg123 (LGPL-2.1) for MP3, in `vendor/mp3-runtime`.
- libopus, opusfile, libopusenc, opus-tools (BSD) and libogg (BSD-3-Clause)
  for Opus, in `vendor/opus-runtime`.
- refalac from qaac, with Apple's ALAC codec (Apache-2.0), in
  `vendor/alac-runtime`.
- libburn (GPL-2.0-or-later) for CD writing on Linux, in `native/disc-writer`,
  with JSON for Modern C++ (MIT).
- libebur128 (MIT) and KISS FFT (BSD-3-Clause) in `native/audio-kernels`.

[`pyproject.toml`](../pyproject.toml) declares the dependencies.
[`vendor/flac-runtime/README.md`](../vendor/flac-runtime/README.md) gives the
FLAC packaging and license details.

HTTPX handles downloads, Pillow reads artwork, and psutil helps manage encoder
and import processes. SQLite stores saved disc information. pybind11 connects
the audio-processing code to Python. packaging reads installed component names
and dependencies for the license viewer.

Explicit CD-quality import conversion uses
[python-soxr and libsoxr](https://python-soxr.readthedocs.io/en/stable/)
for streaming resampling, and NumPy for sample conversion and TPDF dither.
Their installed package metadata supplies the bundled license notices.

AccurateRip and CUETools DB provide verification and recovery data. MusicBrainz
and Cover Art Archive provide metadata and artwork.
[Online verification](verification/ONLINE_VERIFICATION.md),
[CTDB](verification/CTDB.md) and [metadata](metadata/METADATA.md) document
their service integrations.

## Reading licenses offline

**View License** opens the GPLv3 text included with the app. **Third-party
Notices** reads the license files shipped with installed dependencies. It follows
the application's dependencies, including enabled extras and platform conditions,
and leaves out development tools that are not application dependencies.

Some Qt wheels omit license texts. The app includes copies of the standard
licenses those wheels name, taken from Qt for Python 6.12.0. Their source URLs
are in
[`licenses/README.md`](../src/openaudiocopy/licenses/README.md).
If another installed component lacks a notice, the viewer says so. This viewer
does not replace checking third-party notices when preparing a release.

The app and audio-core packages declare GPL-3.0-only. Both include the GPL text.
The audio-core package also carries pybind11's original notice. Keep the copies
of the GPL identical to the root `LICENSE` file.

## Disc writing

The native Linux writer uses [libburn 1.5.8](https://dev.lovelyhq.com/libburnia/web/wiki/Libburn), GPL-2.0-or-later.
Its pinned source archive and license are in `native/disc-writer/vendor`.
The table that names CD-R manufacturers from a disc's ATIP lead-in comes from
libburn 1.5.8 (`libburn/util.c`, Copyright (c) 2006 - 2013 Thomas Schmitt,
GPL-2.0-or-later). OAC uses it on every platform, under GPL version 3, in
[`core/writing/manufacturers.py`](../src/openaudiocopy/core/writing/manufacturers.py).
The helper uses [nlohmann/json 3.12.0](https://github.com/nlohmann/json), MIT.
[Backend research](writing/BACKENDS.md) records upstream references. cdrdao is
not a runtime dependency.
