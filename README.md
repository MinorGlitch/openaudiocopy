# OpenAudioCopy

A cross-platform Qt6 desktop UI with EAC's layout and workflow structure,
written in Python with PySide6. The code and SVG icons are newly authored.
The headless core extracts audio discs into WAV, verified FLAC or MP3 files with sample
offset correction, gap policies, secure recovery and online/offline AccurateRip
verification. A modular hardware layer provides macOS, Windows and Linux drive discovery and
sequential CD audio reading. A shared [cache-reading layer](docs/CACHE_READING.md)
applies per-drive cache settings beneath secure recovery. [Per-drive detection and saved settings](docs/DRIVE_DETECTION.md) configure
cache handling, overlap alignment and C2 use directly. Physical validation remains deferred.
See [hardware architecture](docs/HARDWARE.md).

**Action → Detect Gaps** discovers pregaps through A/B/C retrieval with automatic
selection, per-drive overrides and accuracy settings. CUE/image operations also
discover higher indices. Method A uses addressed
subchannel reads. Session-aware extraction preserves actual lead-outs and skips
data and intersession areas. Results are staged before applying them to the loaded
disc. See [disc layout discovery and its current limits](docs/DISC_LAYOUT.md).

**Copy Image & Create CUE Sheet → Uncompressed** writes session-safe audio images
and CUE sheets through the same extraction pipeline. Track extraction offers
optional CUE output, including EAC's noncompliant arrangement. Standalone CUE
commands discover missing gaps/indices, then save without requiring audio files. See
[audio output, gap arrangements and compatibility](docs/AUDIO_OUTPUT.md).

**Tools → Split WAV By CUE Sheet** splits saved WAV or FLAC audio using its CUE,
including multiple files and EAC's noncompliant arrangement. Choose gaps appended
to the previous or next track, omitted gaps, or individual indices. Output uses
native naming, optional processing and the existing encoder presets without
rereading a disc. See [CUE import and image splitting](docs/CUE_SPLITTING.md).

**Tools → Compare WAVs** compares saved WAV or FLAC audio, detects bounded sample
offsets, lists differences and unmatched edges, and auditions corresponding
regions. It distinguishes identical complete audio from matching shifted overlap.
See [audio-file comparison](docs/AUDIO_COMPARISON.md).

**Copy Range** extracts an inclusive sector selection after Save As, with live
audition and track/gap snapping. **Copy Selected Tracks Index-Based** discovers
indices and writes separate pregap and index files. Both use the shared reading,
verification and encoding pipeline. See [range and index extraction](docs/RANGE_EXTRACTION.md).

**Copy Selected Tracks Catalog** writes short excerpts with configurable start,
length and stereo fades. It shares the reader, encoder queue and output checks;
source-read checksums stay separate from processed-file CRCs. See
[catalog extraction and PCM processing](docs/CATALOG_EXTRACTION.md).

**Compressed** track, image, range, index and catalog commands use native output presets. Configure
FLAC level or MP3 CBR/ABR/VBR settings, metadata, artwork and an optional encoder executable under
**Compression Options → Output Presets**. Multiple presets share one extraction.
The compression queue supports cancellation and retry from retained PCM without
rereading the disc. Final FLAC files are decoded and compared against the
extracted PCM before publication. See [encoding architecture and limits](docs/ENCODING.md).

**Tools → Compress WAVs** and **Tools → Decompress** convert saved WAV/FLAC/MP3 files
without a drive. They reuse output presets, metadata, naming and the persistent
queue, validate exact PCM, and keep the originals unchanged. Metadata losses are
shown before starting. See [file conversion](docs/FILE_CONVERSION.md) and [MP3 integration](docs/MP3.md).

The metadata toolbar's dropdown selects a source and changes its SVG icon.
**Get CD Information** reviews local-library and MusicBrainz metadata, with
explicit Cover Art Archive preview and selection. Accepted metadata and artwork
update the loaded CD and its library record and feed encoded output. **EAC Options →
Filename** configures folder, track, image and CUE naming. Online MusicBrainz lookup
needs a contact configured in Metadata Options; a permanent project contact is
deferred. See [metadata, artwork and naming](docs/METADATA.md).

**Database → Get CD Information From → CD-TEXT** reads disc text and UPC/MCN/ISRC
through the same review and local-library workflow. Multiple languages are selectable;
accepted codes reach CUE, FLAC and MP3 output. Optional CUE code retrieval uses the
same drive service. See [disc metadata](docs/DISC_METADATA.md).

**Action → Test Gaps On Silence (F3)** discovers missing gaps, measures exact
silence and peak level, and lets you audition each gap. Unreadable or unknown
gaps remain inconclusive. Virtual hidden-audio and read-error scenarios exercise
the same pipeline. See [gap analysis and audition](docs/GAP_SILENCE.md).

Highlight tracks and use the transport controls to listen through Qt audio output.
**OAC → Playback Options** selects an output and volume. The same service powers
Copy Range preview and saved-file suspicious-position audition, including the
virtual disc. See [playback architecture and validation](docs/PLAYBACK.md).

## Run

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```sh
git submodule update --init --recursive
uv sync --locked
uv run openaudiocopy
```

To extract generated audio without a physical CD:

```sh
uv run openaudiocopy --virtual-disc
```

Select tracks, use Copy Selected Tracks → Uncompressed or F5, choose an existing
output folder and press Start extraction. Each job creates a new child folder
containing finished WAV files and `job.json`. Reports show PCM CRC-32, SHA-256 and
the result of rereading the output. These are local integrity checks. The source
contains quiet generated stereo chords. A cancelled job keeps earlier completed tracks and
removes unfinished temporary audio.
Without an album-folder template the child folder has a unique job ID. With a
template it uses the resolved album path and rejects an existing final folder.

Before extraction, choose online AccurateRip lookup, cached offline data, or a
local binary response using **Load AccurateRip data…**. The engine calculates
v1/v2 checksums for canonical tracks and reports Verified, Mismatched, Absent,
Incomplete or Unavailable. Disabling AccurateRip reports Not run. The virtual
workspace supplies bundled AccurateRip and CTDB responses automatically, including
synthetic confidence values. These are demonstration data, not live verification.
Its closed service transport never sends generated disc identities to the internet.

**Help → Virtual CD drive…** offers a full 12-track album, short test albums,
CD Extra and configurable read/service conditions. Extraction uses the real PCM
pipeline and applies the selected sample correction and gap policy. Gap/index
discovery, image/CUE export, metadata, artwork, encoding and repair use their normal
application workflows. See [the workspace guide](docs/virtual-disc.md).

Unavailable boundary samples either fail extraction or are filled with explicitly
reported silence, according to the fill-missing-samples setting. AccurateRip checks
its defined checksum window; its success does not conceal missing samples outside
that window. Drive overreading is not connected. Optional normalization, silence
trimming and catalog fades use the shared processing pipeline.

[CUETools DB verification](docs/CTDB.md) compares complete audio programs through
the same corrected stream, for both track and image output. The extraction dialog
supports online/cache lookup and saved XML responses, with separate Test and Copy
results in the UI and logs. [CTDB repair](docs/CTDB_REPAIR.md) offers an explicit, validated replacement of
the same output files. Submission remains separate work.

[Extraction logs](docs/EXTRACTION_LOGS.md) follow the EAC report
structure, with measured native speed/quality, separate Test/Copy evidence and
per-track CTDB outcomes. Save Log supports UTF-16LE replacement and append;
repair preserves the original read report.

Drive Options → Extraction Method selects Secure or Burst. Secure mode compares
independent reads, aligns overlap when accurate-stream support is disabled,
excludes C2-marked frames when enabled and retries within the selected recovery
quality's budget. Exhausted recovery fails the track and reports unresolved
regions. Read agreement and AccurateRip verification are separate results.
Fast and Paranoid modes are not connected. See
[secure extraction](docs/SECURE_EXTRACTION.md) for acceptance rules and limits.

`--demo` also opens the virtual workspace. F9–F12 open settings. F2 edits a
track name; Space checks highlighted rows. Unimplemented commands remain marked;
there is no simulated extraction-success workflow.

EAC Options → General → Appearance selects **System native** or the
**OpenAudioCopy** theme, with **Auto**, **Light** and **Dark** color modes. OK saves
and applies the choice immediately; Cancel discards it. Auto follows the system.
These preferences are included in native CFG profiles.

Qt is included in the PySide6 wheels. Python 3.14 and dependencies are managed by
uv. Development tools are locked in `uv.lock`. The SQLCE import reader is pinned
to [our fork](https://github.com/MinorGlitch/sqlce/tree/openaudiocopy) as the
`vendor/sqlce` Git submodule, with its general fixes on `fix/parser-bounds`. It
also needs a C++20 compiler when building from source (Xcode Command Line Tools,
MSVC Build Tools, or a Linux C++ toolchain). It is built as a separate wheel.
The first-party `native/audio-kernels` package uses the same C++20 build tools
for CTDB verification/repair, AccurateRip and PCM peak arithmetic.
Release installations use platform wheels;
there is no runtime compilation. See [audio performance](docs/PERFORMANCE.md)
for benchmarks, native checks and fast virtual-disc operation.

## Profiles and library

Profiles use readable UTF-8 INI `.cfg` files. The library uses native SQLite.
Use EAC → Profiles → Import Profile to review EAC or native profile settings,
then select the saved profile to apply it. Drive presets remain unassigned
unless you explicitly choose a device. Database → Import Database reads an EAC
SQLCE library, shows conflicts, and commits the reviewed records in one
transaction. Database → Browse Database opens the native metadata editor.

Import is one-way. Temporary source copies and decoded legacy structures are
discarded; original files remain unchanged. There is no EAC export or prototype
QSettings migration. Unsupported fields are listed before import. Recognized
encoder settings become typed output presets; legacy command templates are
discarded. Imported executable paths require review and never run during import.

[Native schemas and import contracts](docs/PERSISTENCE.md) describes the formats,
matching rules, supported input, and validation limits.

## Code structure

- `ui/main_window.py` composes widgets and connects signals.
- `ui/controller.py` handles UI commands and coordinates dialogs.
- `ui/state.py` contains disc/track presentation data, separate from any audio core.
- `ui/models/tracks.py` owns table roles, editing, checkmarks and stable sorting.
- `ui/widgets/` contains metadata, transport, artwork, table and profile views.
- `ui/settings/` contains preference pages and the staged setup wizard.
- `ui/workflows/` contains progress, results, range, queue and AccurateRip views.
- `preferences/` owns validated settings, CFG files and named profiles, without Qt.
- `library/` owns native disc metadata, SQLite access and import merge decisions.
- `metadata/` owns provider contracts, reviewable field selection and artwork validation.
- `external/` owns service adapters and shared bounded HTTP/cache infrastructure.
- `application/metadata.py` coordinates local-first lookup and native saves.
- `importing/` converts external input into native records; `eac/` owns legacy formats.
- `ui/persistence_controller.py` connects file selection, import review and library editing.
- `ui/theme.py` owns native/stock theme selection, light/dark palettes and system
  appearance updates. `ui/assets/` holds original SVGs.
- `ui/engine_bridge.py` owns background extraction and delivers events on the GUI thread.
- `encoding/` owns codec adapters, managed processes, the output queue and PCM lifetime.
- `audiofiles/` supplies bounded WAV/FLAC/MP3 reads for splitting and saved-file playback.
- `core/cue/` parses CUE sheets and plans file-based track/index intervals.
- `application/splitting/` coordinates file validation, rendering and output publication.
- `core/models/` and `core/planning/` define immutable geometry, units and job plans.
- `core/layout/` validates raw Q and discovers pregaps and index transitions.
- `core/extraction/` applies sequential or secure reading beneath sample/gap routing.
- `core/extraction/secure/` separates alignment, sample reconstruction, original-frame
  evidence, consensus and retries.
- `core/pcm/` accumulates CRC, SHA-256 and AccurateRip v1/v2 across read blocks.
- `core/verification/accuraterip/` handles disc IDs, local responses and matching policy.
- `core/jobs/` coordinates cancellation, progress and structured partial results.
- `demo/` composes the virtual UI workspace, simulated drive and bundled services.
- `devices/virtual.py` supplies small PCM sources and faults for algorithm fixtures.
- `devices/hardware/` owns discovery, media/session validation and isolated native adapters.
- `outputs/` owns temporary storage, WAV/CUE output, payload checks and reports.

The PCM core has no Qt dependency and uses the standard library. External lookup
uses HTTPX, and artwork validation uses Pillow. Core jobs run
synchronously on a caller-selected worker; the Qt bridge supplies that worker
for the desktop app. No EAC binary, resource interpreter or recovered
implementation is loaded by the application.

Settings edits are staged until OK or wizard Finish. Cancel discards them.
Profiles save and restore the same preferences. `current.cfg` and `profiles/`
live in Qt's application configuration directory; `library.sqlite` lives in its
application data directory. Qt only chooses these paths: storage accepts explicit
paths and works without Qt. Tests and screenshot generation use temporary files.

## Develop and verify

The [EAC parity audit](docs/EAC_PARITY_AUDIT.md) records implemented features,
remaining work and validation requirements against EAC 1.8.

```sh
uv run python scripts/check.py  # Ruff, formatting, Pyrefly, Qt tests
uv run ruff check --fix .
uv run ruff format .
uv run pyrefly check
uv run python scripts/render_ui.py
uv run python scripts/render_core.py  # Actual extraction into temporary storage
uv build --all-packages
uv run python scripts/check_package.py  # Clean installation of all five built wheels
```

Pre-commit hooks are installed in this checkout. For another checkout, run
`uv run pre-commit install`. CI is configured for macOS, Linux and Windows.
`uv build --all-packages` creates app, audio kernels, SQL CE reader and pinned FLAC
and MP3 runtime wheels and source distributions. Distribute all five wheels;
the kernels, reader and codec runtime wheels are platform-specific. The codec
source packages include the pinned upstream archives and build recipes; binary
wheels include their licenses.

The **Installers** GitHub Actions workflow builds Windows setup executables,
macOS DMGs for Apple Silicon and Intel, and Linux x86_64 tarballs, AppImages and
Flatpak bundles on pushes, pull requests and manual runs. These include Python,
Qt, native extensions and codecs. Download them from the run's artifacts.
See [packaging and local builds](docs/PACKAGING.md) for commands, platform
requirements, smoke checks and the current signing limitations.

[UI references and verification](docs/UI_REFERENCE.md) explains the comparison
sources, intentional differences, backend exclusions and platform limits.
[Core architecture and contracts](docs/CORE.md) describes ownership, correctness,
failure behavior and the remaining milestones.

Drive-offset lookup/calibration and online AccurateRip verification are connected.
Use Configure AccurateRip to save a correction for the loaded drive. Extraction
can retrieve a database snapshot online, use cached data offline, or accept a local
response file. See [architecture, behavior and validation](docs/ONLINE_VERIFICATION.md).

### Virtual CD workspace

Use **Help → Virtual CD drive…** or `uv run openaudiocopy --virtual-disc` to test
without hardware. It includes a 12-track, 53:47 album, short test discs, CD Extra,
recoverable/persistent faults, and offline metadata, artwork, AccurateRip and CTDB
responses. Extraction, encoding and repair write real files through the normal
engine. See [the virtual workspace guide](docs/virtual-disc.md) for conditions,
fast test commands and storage details.

Peak measurement, optional normalization and leading/trailing silence trimming
use the shared PCM pipeline. See [normalization](docs/NORMALIZATION.md) and
[trimming, checksum coverage and CUE behavior](docs/SILENCE_TRIMMING.md).
