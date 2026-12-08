# Application packaging

The `Installers` workflow runs for release tags (`v*`) and when started by
hand, from the Actions tab or with `gh workflow run installers.yml`. Ordinary
commits run only CI, whose package jobs build and check the wheels. Each job
freezes OpenAudioCopy and Drive Check with the
locked PyInstaller version on its own architecture, then creates and tests the
packages below. The build artifacts stay on the workflow run for 14 days.

For a release tag, a last job gathers every package and one combined
`SHA256SUMS.txt` into a draft GitHub release, with the notes from
`packaging/release-notes/<version>.md`. `scripts/collect_release.py` refuses a
tag that differs from the version in `pyproject.toml` and a release that lacks a
platform. Alphas, betas and release candidates are marked as pre-releases. The
draft is published by hand after its notes are read.

To release, write the notes, update the version if needed, then tag the commit:

```sh
git tag v0.1.0b1
git push origin v0.1.0b1
```

| Platform | Runner | OpenAudioCopy | Drive Check |
| --- | --- | --- | --- |
| Windows x86_64 | `windows-2022` | Inno Setup `.exe` installer | Portable `.zip` |
| Windows arm64 | `windows-11-arm` | Inno Setup `.exe` installer | Portable `.zip` |
| macOS universal | `macos-15` and `macos-15-intel`, fused on `macos-15` | `.dmg` | `.dmg` |
| Linux x86_64 | `ubuntu-22.04` | `.tar.gz`, `.AppImage` | `.tar.gz`, `.AppImage` |
| Linux aarch64 | `ubuntu-24.04-arm` | `.tar.gz`, `.AppImage` | `.tar.gz`, `.AppImage` |

The two Linux packages hold different libraries. The AppImage carries every
library its programs need, so it runs on any distribution with a recent enough
glibc. The `.tar.gz` behaves like a distribution's package: it carries Python,
Qt, numpy, Pillow and OpenAudioCopy's own libraries, and uses the system's
libraries for the rest, such as X11, Wayland, GLib, D-Bus, fontconfig, CUPS and
PulseAudio. The build therefore freezes each program twice on Linux, the second
time with PyInstaller's `exclude_system_libraries`. It keeps the X11 helper
libraries Qt's X11 plugin needs, which many distributions do not install with
the desktop (`KEPT_SYSTEM_LIBRARIES` in `packaging/bundle_parts.py`).

Every library the programs link to must be installed on the Linux build
machine, so the AppImage carries it. PyInstaller only warns about a library it
cannot find, so `build_installers.py` checks the frozen bundle with `ldd` and
fails, naming each missing library. The Installers workflow installs them with
apt before building.

OpenAudioCopy's files are named `OpenAudioCopy-<version>-<platform>-<architecture>`
and Drive Check's `OpenAudioCopy-DriveCheck-<version>-<platform>-<architecture>`.
Both carry the version from the root `pyproject.toml`, because Drive Check tests
the code of that release. Each program's packages go to their own folder,
`dist/installers/app` or `dist/installers/drive-check`, with a SHA-256 checksum
list and a JSON build record, and each job uploads them as two artifacts. The
macOS jobs upload their frozen halves under `macos-half-*` names for a day; the
universal job deletes them once it has fused them.

## Version and build date

The root `pyproject.toml` holds the only version, in Python's notation, such as
`0.1.0b1` for the first beta. Everything else reads it from the installed
package metadata through `openaudiocopy.core.release`: logs and manifests, CUE
sheets, WAV and ID3 tags, HTTP user agents, package names and the title bar.

The title bar shows it as people read it, `OpenAudioCopy v0.1.0beta-1`, followed
by the day the package was built, as EAC shows its version and date. Before
freezing, `build_installers.py` writes that day to `build-info.json`, and both
programs carry it beside the `openaudiocopy` package. `SOURCE_DATE_EPOCH` fixes
the day for a reproducible build. A source checkout has no build day, so its
title ends in `development build`.

macOS bundle versions and the Windows file version hold numbers only, so they
use the version's numeric part, `0.1.0`. The installers and archives keep the
full version in their names.

Flatpak is not built for now. `packaging/linux/flatpak.json` and
`--prepare-flatpak` remain, and the manifest and its tests will be revisited
before Flatpak returns to CI.

## Local builds

Run these commands on the OS and architecture you intend to distribute:

```sh
git submodule update --init --recursive
uv sync --locked --no-dev --group packaging --no-editable --reinstall
uv run --locked --no-sync python scripts/build_installers.py
```

The build needs installed wheels, because PyInstaller cannot reliably discover
the import hooks that editable native packages use. `--no-dev` leaves the
development tools out of the environment, so PyInstaller cannot follow optional
imports into them; the `packaging` group brings PyInstaller and Drive Check.

The project's hooks in `packaging/hooks` replace PyInstaller's own for four
PySide6 modules. They leave out what the programs never use: Qt's translations,
the on-screen keyboard and GTK theme plugins, Qt's TLS backends and
QtMultimedia's media backends. A plugin that is not collected brings none of
its libraries, so Qt Quick, QML, FFmpeg and the build machine's GTK stay out.
The programs depend on `pyside6-essentials` and `pyside6-addons` directly,
because the `pyside6` package would also install Qt WebEngine and Qt Pdf. Keep `--no-sync` on
subsequent commands so uv does not switch them back to editable installs.
`--reinstall` prevents a cached workspace wheel from hiding source changes.
`uv sync --locked` restores the usual development environment afterward.

The build work directory is `build/installers/`. Distributable files go to
`dist/installers/app/` and `dist/installers/drive-check/`. `--product app` or `--product drive-check` builds one
program; both are built by default. `--bundle-only` stops after freezing and
smoke-testing the bundles. On Linux, the default formats are `tar appimage`.
After unpacking a tarball the programs are `OpenAudioCopy/openaudiocopy` and
`OpenAudioCopyDriveCheck/openaudiocopy-drive-check`. Keep each `_internal`
directory beside its program. Python does not need to be installed.

Windows requires MSVC C++ build tools for the machine's architecture and Inno
Setup 6. The arm64 installer runs only on ARM Windows. soxr publishes no
Windows arm64 wheel, so that build compiles it from source. Supply
`--iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"` if the compiler is not
on PATH. The installer includes a Start menu shortcut and uninstaller, installs
under the user's local application-data directory and does not request elevation.

macOS requires Xcode Command Line Tools. A plain build makes a disk image for
the machine's own architecture. Releases are universal. Not every wheel ships
universal binaries, so each architecture is frozen with `--bundle-only`, and

```sh
python scripts/build_installers.py --macos-universal ARM64_FROZEN X86_64_FROZEN
```

fuses the two `build/installers/frozen` folders. `scripts/macos_universal.py`
copies identical files once, joins differing Mach-O files with `lipo`, signs the
result ad hoc again and lists every file the two builds did not share. The
universal programs are smoke-tested natively and, where Rosetta is installed,
as x86_64. Each DMG holds its app bundle and an Applications shortcut. Drive
Check's bundle is `OpenAudioCopy Drive Check.app`. `packaging/macos/Info.plist` declares the bundle
identity, executable, icon, music category, Retina support and system appearance.
The build inserts both version keys, as the numeric part of the version, and
checks the generated manifest and ad-hoc signature before creating the DMG. The minimum macOS version is 14.4, matching
[Qt 6.12's supported target](https://doc.qt.io/qt-6/macos.html).

Linux requires a C++ toolchain and Qt's desktop libraries. The apt package list
is in `.github/workflows/installers.yml`. The x86_64 bundles are built on Ubuntu
22.04 and require glibc 2.35 or newer. PySide6's aarch64 wheels need glibc 2.39,
so the aarch64 bundles are built on Ubuntu 24.04 and require glibc 2.39 or
newer. Neither runs on musl systems such as Alpine. AppImage construction uses
checksum-pinned appimagetool 1.9.1 for the build machine's architecture and
reuses that tool's embedded runtime. It does not fetch a moving runtime
release. CI tests AppImages with `--appimage-extract-and-run`, so the CI runner
needs no FUSE.

Frozen Linux builds have no Python interpreter for the vendor-command helper.
Both programs therefore carry the helper script and run it through their own
executable, `pkexec <program or AppImage> --vendor-helper`, so the password
prompt still names the packaged program.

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

This script is for disposable runners. It installs Windows setup executables,
mounts DMGs and copies the app bundles out of them, extracts zips and tarballs
and launches AppImages. It uninstalls the Windows build after the check. For a
local executable check without installing anything:

```sh
uv run --locked --no-sync python scripts/check_frozen.py /absolute/path/to/openaudiocopy
```

Drive Check's frozen smoke test opens its window on a virtual disc and runs the
load, sector read, read command and CD-Text tests. It touches no real drive.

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
