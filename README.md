<div align="center">

<img src="assets/branding/png/openaudiocopy-256.png" width="96" height="96" alt="">

<h1>OpenAudioCopy</h1>

<p>Rip, burn and verify audio CDs. Free for Windows, macOS and Linux.</p>

<p>
  <a href="https://openaudiocopy.org/">Website</a> ·
  <a href="https://openaudiocopy.org/docs/">User manual</a> ·
  <a href="https://openaudiocopy.org/download/">Download</a> ·
  <a href="https://openaudiocopy.org/project/development/">Development status</a>
</p>

</div>

OpenAudioCopy copies audio CDs to your computer and burns audio CDs from your
files. It checks both: rips against other people's rips of the same CD, and
burned discs by reading them back.

> [!WARNING]
> **OpenAudioCopy is in beta.** Features, settings, file formats and behaviour
> may change without notice between builds. Settings, profiles and library
> entries saved by an older build may not carry over to a newer one, and
> anything a new build cannot read is set aside. Keep your original discs and
> check important rips before you rely on them.

[![The OpenAudioCopy main window with the Open Horizons virtual album loaded](docs/screenshots/openaudiocopy.png)](docs/screenshots/openaudiocopy.png)

## What it does

**Ripping**

- Secure extraction that reads doubtful passages again and compares the reads,
  with Test & Copy and read-offset correction.
- Drive setup that detects caching and C2 support, finds the read offset and
  keeps settings for each drive.
- Whole discs, single-file images with CUE sheets, or selected tracks, ranges
  and indices.
- Gap and index detection, hidden audio before track 1, and pre-emphasis
  detection with optional de-emphasis.

**Output**

- WAV, FLAC, ALAC, MP3 and Opus, or any command-line encoder. One extraction
  can write several formats.
- Tags, cover art, ReplayGain, playlists, and file and folder names from
  templates.
- Extraction logs in EAC's format, with the result of every track.

**Verification**

- AccurateRip and CUETools DB checks for every rip, and repair from CUETools DB.
- Verification and repair of rips saved earlier, including CUE images.

**Album information**

- Lookup from MusicBrainz, GNUDB, CUETools DB and the commercial GD3 service,
  with cover art, CD-Text and lyrics from LRCLIB.
- A library of every disc you have loaded, with batch lookup and export.

**Burning**

- A CD layout editor for files and CUE sheets, with gaps, indices, CD-Text,
  ISRC codes and the catalog number.
- Burned discs are read back and compared with the audio that was written.
- CD copies in one drive or two, write-offset calibration, test writes,
  overburning and CD-RW erasing.

**Tools**

- File conversion, CUE image splitting, audio comparison, tag editing and
  renaming, and TAO gap removal.
- An audio editor with effects, noise reduction and spectrograms.
- Recording from an audio input, and disc label printing.
- Import of EAC profiles and album databases.

## Download

Packages and system requirements are on the
[download page](https://openaudiocopy.org/download/).

## Try it without a CD drive

Open **Help → Virtual CD drive** to load *Open Horizons*, a 12-track test album
with generated audio, cover art and offline verification data. Ripping,
verification and burning all work with it, using a virtual recorder.

## Build from source

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and a
C++20 compiler. uv installs Python and the dependencies.

```sh
git clone --recurse-submodules https://github.com/MinorGlitch/openaudiocopy.git
cd openaudiocopy
uv sync --locked
uv run --locked openaudiocopy
```

Run all checks with `uv run --locked python scripts/check.py`. Platform
packages, Linux libraries and the other steps are in
[Build from source](https://openaudiocopy.org/developers/build/).

## Developer documentation

The [docs](docs/README.md) folder describes how OpenAudioCopy works. Start with:

- [Core architecture](docs/architecture/CORE.md) and [drive access](docs/architecture/HARDWARE.md)
- [Secure extraction](docs/extraction/SECURE_EXTRACTION.md)
- [AccurateRip and CUETools DB verification](docs/verification/ONLINE_VERIFICATION.md)
- [Extraction logs](docs/extraction/EXTRACTION_LOGS.md)
- [Audio CD writing](docs/writing/CD_WRITING.md)
- [Virtual discs and test scenarios](docs/development/VIRTUAL_DISC.md)
- [Building installers](docs/development/PACKAGING.md)

## Reporting a problem

Include your operating system, the app version, the steps that cause the
problem and the extraction log. For a drive problem, include the drive model
and how it is connected.

## Acknowledgements and license

OpenAudioCopy's interface and extraction workflows are based on
[Exact Audio Copy](https://www.exactaudiocopy.de/) by Andre Wiethoff. See
[acknowledgements](docs/ACKNOWLEDGEMENTS.md) for other credits.

OpenAudioCopy is licensed under [GPL-3.0-only](LICENSE). Third-party components
keep their own licenses.
