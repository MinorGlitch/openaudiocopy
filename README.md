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

OpenAudioCopy is a free, open-source CD ripper. It saves audio CDs as WAV, FLAC, ALAC, MP3 or Opus and checks extractions with AccurateRip and CUETools DB. The extraction log
records read errors and verification results.

> OpenAudioCopy is in active, early development.

[![OpenAudioCopy on macOS with the Open Horizons virtual album loaded](docs/screenshots/openaudiocopy.png)](docs/screenshots/openaudiocopy.png)

## Features

- [Automatic disc and completion workflows](docs/AUTOMATIC_WORKFLOWS.md), including
  saved metadata, provider lookup, extraction limits, cooling and output playlists.
- [Audio CD authoring and writing](docs/CD_WRITING.md), with native platform
  backends, read-back comparison and an offline virtual recorder.
- [CD copying and writer-offset calibration](docs/CD_COPYING_AND_CALIBRATION.md),
  with retained source images, disc swaps and separate read/write corrections.
- [Audio recording and loop recording](docs/RECORDING.md), with rolling history,
  input meters, optional listening and an offline virtual input.
- [Library management and batch metadata lookup](docs/LIBRARY.md): search saved
  discs, review provider results, and back up or export the native library.
- [Hidden audio before track 1](docs/HTOA.md): discovery, audition and separate copying.
- [Disc labels](docs/DISC_LABELS.md): lay an album's cover or a picture of its disc
  out on a disc and print it on a disc tray printer or a sheet of round labels.
- [Setup wizard](docs/SETUP.md) with drive testing, offset lookup, connection names
  and tray identification, plus output and metadata settings.
- Secure and burst extraction, drive-offset correction, and separate Test & Copy
  passes.
- [Finish interrupted encoding and publication](docs/RESUMABLE_EXTRACTION.md) after
  restarting the app, without reading the disc again.
- AccurateRip verification, CUETools DB verification and repair, and extraction
  logs with track results and read errors.
- [Verification and reviewed repair of saved WAV/FLAC/ALAC rips](docs/SAVED_RIPS.md),
  including CUE images and complete track sets.
- WAV, FLAC, ALAC, MP3 and Opus output. Use several presets for one extraction, with tags
  and cover artwork.
- Disc images and CUE sheets, gap and index detection, and extraction of selected
  tracks, ranges or indices.
- Album information from MusicBrainz, AccurateRip, CUETools DB, GNUDB and GD3
  (requires compatible service access), with cover artwork and CD-Text.
- Batch file conversion, CUE-based image splitting, audio-file comparison and
  playback.
- [TAO image gap removal](docs/TAO_IMAGES.md) with reviewed cuts, plus
  [.CDT import/export and CD-Text language selection](docs/DISC_METADATA.md#cd-text-files-and-languages).
- Batch tag editing and tag-based file/folder renaming for FLAC, MP3, ALAC and Opus, with
  repeated values and artwork preserved. See [tag editing](docs/FILE_TAGGING.md).
- ReplayGain track and album analysis, FLAC/MP3/ALAC/Opus tagging, and optional playback
  adjustment with clipping prevention. See [ReplayGain](docs/REPLAYGAIN.md).
- Audio editing with undo, processing previews and SoX-style spectrograms.
  See the [editor guide](docs/AUDIO_EDITOR.md); an offline example is included.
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

`scripts/check.py lint` and `scripts/check.py test` run one part. GitHub Actions
runs the lint and type checks once, and the tests, native checks and packages
on Windows, macOS and Linux. Installers are built for version tags, on request,
and for changes to packaging, native code or dependencies.

- [Core architecture](docs/CORE.md) and [drive access](docs/HARDWARE.md).
- [Secure extraction](docs/SECURE_EXTRACTION.md).
- [Pre-emphasis detection and de-emphasis](docs/PRE_EMPHASIS.md).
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
