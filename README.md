<div align="center">

<img src="assets/branding/png/openaudiocopy-256.png" width="96" height="96" alt="">

<h1>OpenAudioCopy</h1>

<p>Audio CD extraction and archiving for Windows, macOS and Linux.</p>

<p>
  <a href="https://openaudiocopy.org/">Website</a> ·
  <a href="https://openaudiocopy.org/docs/">User manual</a> ·
  <a href="https://openaudiocopy.org/project/development/">Development status</a>
</p>

</div>

OpenAudioCopy is a free, open-source CD ripper. It saves audio CDs as WAV, FLAC or
MP3 and checks extractions with AccurateRip and CUETools DB. The extraction log
records read errors and verification results.

> OpenAudioCopy is in active, early development.

[![OpenAudioCopy on macOS with the Open Horizons virtual album loaded](docs/screenshots/openaudiocopy.png)](docs/screenshots/openaudiocopy.png)

## Features

- Secure and burst extraction, drive-offset correction, and separate Test & Copy
  passes.
- AccurateRip verification, CUETools DB verification and repair, and extraction
  logs with track results and read errors.
- WAV, FLAC and MP3 output. Save FLAC and MP3 from the same extraction, with tags
  and cover artwork.
- Disc images and CUE sheets, gap and index detection, and extraction of selected
  tracks, ranges or indices.
- Album information from MusicBrainz, artwork from Cover Art Archive, and CD-Text
  and identifiers read from the disc.
- Batch file conversion, CUE-based image splitting, audio-file comparison and
  playback.
- Saved drive settings, output presets and filename templates, with import of
  EAC profiles and album databases.

## Download

Download a development build from the
[Installers workflow](https://github.com/MinorGlitch/openaudiocopy/actions/workflows/installers.yml).
Open a successful run and choose your platform under **Artifacts**. A GitHub
account is required to download these builds. See the
[packaging guide](docs/PACKAGING.md) for system requirements and signing status.

### Try it without a CD drive

Open **Help → Virtual CD drive** to load *Open Horizons*, the included 12-track
test album. It has generated audio, cover artwork and offline verification data.
You can extract tracks, convert the files and try the read-error scenarios.

## Run from source

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and a C++20
compiler: Xcode Command Line Tools on macOS, MSVC Build Tools on Windows, or a
C++ toolchain on Linux. uv manages Python 3.14 and the project dependencies.
Linux also needs Qt's desktop libraries; the package list is in the
[build instructions](docs/PACKAGING.md#local-builds).

```sh
git clone --recurse-submodules https://github.com/MinorGlitch/openaudiocopy.git
cd openaudiocopy
uv sync --locked
uv run --locked openaudiocopy
```

If you already cloned the repository, run
`git submodule update --init --recursive` before `uv sync --locked`.

To start with the virtual album loaded:

```sh
uv run --locked openaudiocopy --virtual-disc
```

## Development

OpenAudioCopy is written in Python and C++, with a PySide6 desktop interface.

Run the formatting, lint, type and test checks with:

```sh
uv run --locked python scripts/check.py
```

GitHub Actions runs these checks on Windows, macOS and Linux.

- [Core architecture](docs/CORE.md) and [drive access](docs/HARDWARE.md).
- [Secure extraction](docs/SECURE_EXTRACTION.md).
- [Encoding](docs/ENCODING.md), [MP3](docs/MP3.md) and
  [file conversion](docs/FILE_CONVERSION.md).
- [Virtual discs and test scenarios](docs/virtual-disc.md).
- [Building installers](docs/PACKAGING.md).

For a bug report, include your operating system, app version, steps to reproduce
and the relevant extraction log. For drive problems, include the drive model and
how it is connected.

## Acknowledgements and license

OpenAudioCopy's interface and extraction workflows are based on
[Exact Audio Copy](https://www.exactaudiocopy.de/) by Andre Wiethoff.
See [acknowledgements](docs/ACKNOWLEDGEMENTS.md) for additional credits.

OpenAudioCopy is licensed under [GPL-3.0-only](LICENSE). Third-party components
retain their own licenses.
