# Application packaging

The `Installers` workflow runs on pushes, pull requests and manual dispatches.
Each platform builds its own native payload with the locked PyInstaller version,
then creates and tests the distribution formats below. The build artifacts stay
on the workflow run for 14 days. The workflow publishes nothing to GitHub
Releases or Flathub.

| Platform | Runner | Output |
| --- | --- | --- |
| Windows x86_64 | `windows-2022` | Per-user Inno Setup `.exe` installer with uninstall support |
| macOS Apple Silicon | `macos-15` | Drag-to-Applications `.dmg` |
| macOS Intel | `macos-15-intel` | Separate Intel `.dmg` |
| Linux x86_64 | `ubuntu-22.04` | Executable directory in `.tar.gz`, `.AppImage` |
| Linux Flatpak | `ubuntu-latest`, Freedesktop 25.08 container | `.flatpak` |

Files use `OpenAudioCopy-<version>-<platform>-<architecture>` names. Each
platform also produces a SHA-256 checksum list. Native builds include a JSON
build summary. Versions come from `pyproject.toml`. Linux and Windows ARM builds
are not configured yet.

## Local builds

Run these commands on the OS and architecture you intend to distribute:

```sh
git submodule update --init --recursive
uv sync --locked --group packaging --no-editable --reinstall
uv run --locked --no-sync python scripts/build_installers.py
```

The build needs installed wheels, because PyInstaller cannot reliably discover
the import hooks that editable native packages use. Keep `--no-sync` on
subsequent commands so uv does not switch them back to editable installs.
`--reinstall` prevents a cached workspace wheel from hiding source changes.
`uv sync --locked` restores the usual development environment afterward.

The build work directory is `build/installers/`. Distributable files go to
`dist/installers/`. `--bundle-only` builds only the executable bundle. On
Linux, the default formats are `tar appimage`. The standalone Linux
executable is `OpenAudioCopy/openaudiocopy` after unpacking the tarball. Keep its
`_internal` directory beside it. Python does not need to be installed.

Windows requires MSVC C++ build tools and Inno Setup 6. Supply
`--iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"` if the compiler is not
on PATH. The installer includes a Start menu shortcut and uninstaller, installs
under the user's local application-data directory and does not request elevation.

macOS requires Xcode Command Line Tools. The DMG contains `OpenAudioCopy.app`
and an Applications shortcut. `packaging/macos/Info.plist` declares the bundle
identity, executable, icon, music category, Retina support and system appearance.
The build inserts both version keys and checks the generated manifest and ad-hoc
signature before creating the DMG. The minimum macOS version is 14.4, matching
[Qt 6.12's supported target](https://doc.qt.io/qt-6/macos.html).

Linux requires a C++ toolchain and Qt's desktop libraries. The apt package list
is in `.github/workflows/installers.yml`. CI builds the portable bundles on
Ubuntu 22.04, and they require glibc 2.35 or newer. They do not run on musl
systems such as Alpine. AppImage construction uses checksum-pinned appimagetool
1.9.1 and reuses that tool's embedded runtime. It does not fetch a moving
runtime release. CI tests AppImages with `--appimage-extract-and-run`, so the
CI runner needs no FUSE.

Flatpak CI uses the upstream
[Flatpak builder action](https://github.com/flatpak/flatpak-github-actions)
inside Flathub's `freedesktop-25.08` build container. A separate job downloads the
tested Linux tarball, stages its frozen application with `--prepare-flatpak`,
and builds the manifest. It installs and smoke-tests the resulting Flatpak before
uploading it as a separate artifact. The native Linux job needs no host Flatpak
installation.

For local Flatpak builds, install `flatpak` and `flatpak-builder` 1.4 or newer,
then prepare the runtime and SDK:

```sh
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --user flathub org.freedesktop.Platform//25.08 org.freedesktop.Sdk//25.08
uv run --locked --no-sync python scripts/build_installers.py --linux-formats flatpak
```

The manifest packages the same frozen application used by the tarball and
AppImage, against Freedesktop 25.08. It builds a CI bundle and is not a Flathub
submission manifest. The manifest disables ELF stripping and debug extraction
to keep PyInstaller's appended executable archive intact. End users can install
the bundle with `flatpak install --user <file>.flatpak` and run
`flatpak run io.github.MinorGlitch.OpenAudioCopy`. The runtime is a separate
download. Once it is installed, the virtual workspace works offline.

The Flatpak grants network access for metadata and verification services,
X11/Wayland and IPC for the GUI, PulseAudio for playback, device access for
optical drives, and host filesystem access for audio, profiles and import and
export. The current native file and drive interfaces need these broad
permissions. The sandbox does not grant permissions the host user lacks.
Physical drive access still depends on host device permissions, and CI has not
validated it. Executables configured outside the Flatpak may require host
libraries that its runtime lacks. Bundled codecs are tested and supported.

## Validation

Before creating an installer, the build runs the frozen executable from a
temporary directory outside the checkout. It opens every bundled virtual album,
loads offline artwork and service responses, extracts a short track to FLAC and
MP3 with the normal output validation, verifies AccurateRip, exercises the isolated
SQLCE worker, checks license resources, and opens and closes the Qt window
offscreen. The build leaves local installation URLs out of the bundle to keep
the builder's checkout path private. The smoke check verifies that they are
absent. In frozen builds the SQLCE worker uses a dedicated entry-point argument,
so it does not try to start the GUI as a Python interpreter.

CI then checks the finished installers with:

```sh
uv run --locked --no-sync python scripts/check_installers.py dist/installers
```

This script is for disposable runners. It installs Windows setup executables and
Flatpaks, mounts DMGs and copies the macOS bundles out of them, extracts
tarballs and launches AppImages. It uninstalls the Windows build after the
check. The Flatpak stays installed on the disposable runner. For a local
executable check without installing anything:

```sh
uv run --locked --no-sync python scripts/check_frozen.py /absolute/path/to/openaudiocopy
```

The `Checks` CI workflow runs the source tests and clean wheel installation
checks separately. Packaging smoke checks do not validate real optical hardware,
audible playback, desktop integration or every virtual-disc scenario.

## Signing and release work

Windows installers are unsigned. macOS bundles have PyInstaller's ad-hoc
signature but no Developer ID signature or Apple notarization. Downloaded builds
can therefore trigger Windows SmartScreen or macOS Gatekeeper. Trusted signing,
notarization, release publishing and update feeds are future work.

Builds include bundled component licenses and metadata. A public release must
also make corresponding application and bundled native sources available, including
the pinned Git submodules (SQLCE, FLAC, libogg, qaac, KISS FFT, libebur128,
nlohmann/json) and the codec release archives under `vendor/`. Publish these
sources and the build scripts with the release, alongside the binaries.

The workspace also builds `openaudiocopy-alac` (refalac) and
`openaudiocopy-opus` (opusenc/opusdec). The application bundle includes their
executables and component notices. Wheel and frozen smoke tests encode both
formats from the offline virtual disc. See [ALAC and Opus](../output/ALAC_OPUS.md).
