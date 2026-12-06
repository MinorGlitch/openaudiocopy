# Native persistence and one-way import

The application owns two formats: UTF-8 INI `.cfg` profiles and a SQLite library.
Qt does not define either format. EAC decoding ends at the import boundary; the
rest of the application sees validated native preferences and disc records.
There is no EAC exporter, retained legacy blob, compatibility database, or
migration from this project's early QSettings prototype.

Unfinished extraction jobs use a separate private SQLite catalog. It stores their
native plans and results; working files stay on the output volume. This does not
change the profile or library schema. See
[Saved extractions](RESUMABLE_EXTRACTION.md).

The working catalogs hold state that only matters until a job is finished: saved
extractions, their output replacements, the Compression Queue and the saved-rips
list. None of them is migrated. `persistence/schema.py` opens them with
`open_database`: a file whose table layout differs from the current one, or
that is no database, is renamed to `<name>.set-aside-<date>-<time>.sqlite3`
beside it and replaced by an empty catalog, and the application says so. A
locked or unwritable file is an error as before.

Records inside these catalogs are written by `RecordCodec`, which computes a
fingerprint of the fields and types of the classes it stores. Two things use it:

- **Saved extractions** store the fingerprint with every record and list a
  record of another format as unreadable; see
  [Saved extractions](RESUMABLE_EXTRACTION.md#extractions-saved-by-another-version).
- **The queue's catalogs** (`encoding.sqlite3`, an extraction's private
  `encodings.sqlite3`, the publication journal and the saved-rips list) carry
  the first 28 bits of the fingerprint as SQLite's `user_version`. A catalog
  with another stamp, or none, that holds queued tasks, attempts, validations,
  loudness results or batches is set aside as a whole. One that holds only
  plain documents, such as a publication journal or the saved-rips list, is
  kept and stamped, so a change to the request classes does not lose it.
  `tests/encoding/test_catalog_format.py` covers both cases.

A saved extraction whose private encoding queue was set aside cannot have its
encoding resumed: Resume reports that its saved encoding tasks are incomplete.
The library is not a working catalog: a library with another layout is still
refused, never replaced.

Each workspace also saves `track-numbering.json`, containing the final displayed
audio track number of its most recently loaded disc. The workspace service owns
this history; normal and virtual workspaces use separate files. Updates use the
existing atomic file replacement helper. The current disc and preceding disc's
number stay in memory so edits and repeated button clicks cannot advance the
sequence accidentally. At the next application session, the saved number becomes
the predecessor for the first loaded disc. Invalid or unwritable history disables
automatic continuation without blocking extraction or replacing a damaged file.

## Profile schema, version 1

Setting names, types, choices and ranges are defined in
[`preferences/schema.py`](../src/openaudiocopy/preferences/schema.py). Values are
strings, booleans, integers or finite decimal numbers. Enum values are semantic
names such as `secure`, `high`, `custom`, and `specified`, rather than UI indexes.

```ini
[profile]
version = 1
name = "Archive"

[extraction]
recovery_quality = "high"
fill_missing_samples = true

[naming]
scheme = "%tracknr2% - %title%"

[encoding]
workers = 2
keep_wave = false

[output.0]
identifier = "archive"
name = "Archive FLAC"
enabled = true
codec = "flac"
compression = 8
executable = ""
write_tags = true
embed_cover = true
folder = null

[device.0]
name = "Archive drive"

[device.0.offset]
read_samples = 6
```

This is a valid abbreviated file. Missing settings use the native schema defaults;
the writer emits all general settings explicitly. Drive sections contain only
the settings belonging to that preset. An optional `device_id` in its header
assigns the preset to one drive: it is the drive's hardware identity (model,
firmware, transport and connection) as sorted JSON. A drive name alone never
assigns a preset to hardware. Offsets are signed stereo PCM sample-frame
counts, not sectors or bytes.

As in EAC, a profile carries the Drive Options of the drive it was saved with.
Save Profile stores the selected drive's current values as its preset,
replacing that drive's earlier preset and keeping the others. Load Profile
writes every assigned preset into its drive's records, together: the drive's
own Drive Options values, its read offset (a different value becomes a manual
offset; an equal one keeps its source), its gap settings, and the feature
choices kept with its detection when the drive has one. The drive need not be
connected. See `application/drive_presets.py`.

Ordered `[output.0]` through `[output.15]` sections hold typed codec presets with
unique identifiers. Empty `executable` selects the bundled runtime. FLAC has an
integer compression level from 0–8; native MP3 settings preserve bitrate mode,
bitrate and quality for future integration. `folder` is an additional preset's
folder template, or null to write in the album folder; a preset saved without
it has none. There is no legacy encoder scheme or command template in this
model. No output sections means an empty preset list.
Native import preserves every preset field, including disabled state, unless
the user explicitly unchecks output-preset import.

Settings are grouped under extraction, general, tools, normalization, naming,
replacements, catalog, directories, write, drive, waveform, encoding, tags,
metadata and editor sections. Nested groups use dots. Current settings live in
`current.cfg`; saved profiles live in `profiles/<name>.cfg`, both under Qt's
application configuration path.

The `[general]` section also stores `theme` (`"native"` or `"stock"`) and
`appearance` (`"auto"`, `"light"` or `"dark"`). Defaults are `"native"` and
`"auto"`. These are native application preferences; EAC imports do not supply
them. They participate in normal CFG saving and profile loading.

The `[shortcuts]` section holds one value per menu command, in `main`,
`editor` and `layout` groups: `default`, empty for no key, or the user's
keys. See [keyboard shortcuts](KEYBOARD_SHORTCUTS.md).

The reader disables interpolation, so `%` templates remain literal. The writer
quotes strings using JSON escapes to preserve Unicode, spaces, quotes and
newlines. Booleans are `true`/`false`. Duplicate options, unknown keys, invalid
ranges, `DEFAULT` overrides and unknown versions are rejected. Files are limited
to 2 MiB. Writes validate first, flush a temporary file, and atomically replace
the destination. Failed saves do not change the active settings snapshot.

Profile names use cross-platform filename rules. Case-only collisions and
symlink destinations are rejected. Import preview records a destination hash and
checks it before an approved overwrite; this detects ordinary intervening edits,
but is not a filesystem transaction spanning unrelated writer processes.

Models and serialization:
[`model.py`](../src/openaudiocopy/preferences/model.py),
[`cfg.py`](../src/openaudiocopy/preferences/cfg.py),
[`store.py`](../src/openaudiocopy/preferences/store.py).

### Current settings

The settings editor only offers active configuration. Encoder settings, tags,
artwork and worker count belong to Output Presets. Metadata connections belong
to the selected provider. Filename templates are shared across output presets;
portable filename sanitizing is automatic. Exact audio comparison and bounded
recording buffers do not need the old EAC exactness or memory-management toggles.

Native profiles contain only current settings. A field a later version removed
is left out when a profile is loaded or imported, and logged; nothing reads it,
and the next save no longer writes it, so an older `current.cfg` still starts
the app with every other setting kept. Code that sets an unknown field is
still rejected. There is
no retired-field reader or migration path. Output presets require all
current serialized fields. EAC imports map supported external options to current
settings and report unsupported options without storing inactive native fields.

EAC's encoder-worker count and CDDB email remain useful. Import maps them to
`encoding/workers` and `metadata/gnudb/email`, respectively. Original files remain
unchanged, and no profile version bump or migration chain is introduced.

The `[network.proxy]` section holds the proxy server, port, authentication
switch, username and password; `[metadata.gd3]` holds the GD3 username,
password and `eac_subscription` (EAC compatibility mode). **Both passwords are
stored as plain text** in `current.cfg`; leaving one empty makes OAC ask for it
once per session instead. These four account fields (`Field.account`) are left
out of named profiles, and loading a profile, or the defaults, keeps the
current ones, so a shared profile carries no credentials. `[database]` `export_line` holds the database
export line. See [Database Options](METADATA.md#database-options).

Drive Options values saved for one drive live in `drive-settings/<identity>.cfg`,
beside `drive-offsets`, `drive-gaps` and `writer-offsets`, keyed the same way by
model, firmware, transport and connection. Each holds only the drive's own
values; the general `drive/*` preferences are the defaults for drives without
them. A record that cannot be read is renamed `.unreadable`, and that drive
uses the general values. A value a later version no longer keeps per drive is
dropped when read.

Saved CD-R types (CD Layout Editor → Test CD-R Capacity) are an
`openaudiocopy-cdr-types` JSON document, `cdr-types.json`, beside the drive and
writer offsets. Each type has a name, manufacturer, nominal and overburn
capacity in sectors and the ATIP lead-in (empty for types imported from EAC).
A file that cannot be read is renamed to `cdr-types.unreadable.json` when the
next type is saved, not converted. The virtual workspace keeps its own file.

## Library schema, version 1

The database schema is defined in
[`library/schema.py`](../src/openaudiocopy/library/schema.py). SQLite's application
ID is `0x4F414343`. Foreign keys are enabled on every connection. Each operation
owns its connection, so Qt and worker threads never share one. Unknown schema
versions and foreign databases are rejected without conversion. During early
development, version 1 defines the current schema directly. There is no migration
chain for earlier development layouts; incompatible databases remain untouched.

| Table | Columns and purpose |
| --- | --- |
| `discs` | `id` UUID primary key; `revision`; nullable `toc_hash`; `content_hash`; nullable `lead_out`; album metadata listed below; `created_at`, `updated_at` |
| `tracks` | `(disc_id, number)` primary key; nullable `title`, `artist`, `composer`, `extended`, `start`, `duration` |
| `metadata_tags` | `(disc_id, track_number, position)` primary key; ordered `name`, `value` pairs, including repeated fields; track zero holds album tags |
| `disc_identifiers` | `(disc_id, scheme, value)` primary key; external IDs indexed by `(scheme, value)` and allowed to identify multiple editions |
| `checksum_results` | `(disc_id, fingerprint)` primary key; track foreign key; algorithm, PCM format, zero-sample policy, purpose, value, origin, optional run ID and coverage, and result-presence status |
| `artwork` | SHA-256 `digest` primary key, `media_type`, original image `data` BLOB; deduplicated by image content |
| `disc_artwork` | `(disc_id, position)` primary key; image `digest` foreign key and semantic `role` (`front`, `back`, `booklet`, `other`) |
| `metadata_queries` | Per-disc/provider jobs; UUID, expected record hash, pending/ready/absent/error/applied state, bounded response, message and timestamps; deleted with the saved disc |
| `schema_migrations` | `version` primary key and `applied_at`; versions describe this native format only |

Album metadata columns are `title`, `artist`, `composer`, `performer`, `conductor`,
`ensemble`, `publisher`, `year`, `genre`, `comment`, `category`, `upc`, `extended`,
`disc_number`, `disc_count`, `track_number_start`, and `various_artists`. Text is
nullable; year remains text to permit partial dates. Numbering is positive when
present. `various_artists` distinguishes unknown from true and false.

Track starts and disc lead-out use signed CD logical sector addresses; duration
is a positive sector count. One sector is 1/75 second, or 588 stereo sample
frames. EAC's absolute frame offsets are converted by subtracting 150. Missing
positions stay null. Imported database records have logical track ordinals;
`track_number_start` is a display/tag preference and never shifts geometry.
An archived record does not confirm the geometry of a physical medium.

`toc_hash` describes complete, contiguous track numbering, all start positions,
and lead-out. It is not generated from incomplete records. It is indexed but
not unique: different metadata editions can share geometry. `content_hash`
includes metadata, tracks, ordered tags, external IDs and artwork hashes, excluding the native
UUID and timestamps. It detects exact repeats. These hashes are internal storage
keys, not AccurateRip or CTDB verification results.

Checksum history uses the same `ChecksumResult` type as extraction jobs.
`run_id` links a computed result to its extraction manifest; imported history
has no invented run ID. Coverage records the disc TOC fingerprint, start frame,
frame count, read offset and processing recipe. Missing historical coverage
remains null. Coverage completeness is nullable: true means all requested samples
were available, false means padding was required, and null means unknown.
Matching requires explicitly complete coverage, equal known definitions and
coverage, and confirmed result presence. A match establishes equal checksums; it does not establish
accuracy. See [checksum definitions and EAC references](EAC_CHECKSUMS.md).

The native model validates text and geometry before writing and after reading.
Track counts are limited to 99, text fields to one million characters, and each
artwork to 32 MiB. Nullable metadata and empty text remain distinguishable on
round-trip. Artwork bytes are retained unchanged. See
[`library/model.py`](../src/openaudiocopy/library/model.py).

## Review and commit

An exact content match is a repeat. Otherwise a unique complete TOC can identify
a merge target. An external ID alone, multiple editions sharing a TOC, or
conflicting incoming rows require a separate/skip decision. Previously imported
exact editions remain repeats even when their IDs and geometry overlap.

The default merge fills missing information and preserves existing nonempty
values. Users can choose imported information, keep a separate edition, or skip.
The imported-information choice replaces supplied fields and preserves fields
absent from the import. Identifiers and artwork are combined, with duplicate
content removed. Review lists conflicting nonempty album and track values.
Checksum history is combined under either merge mode; new history never erases
older results. Its fingerprints make repeated imports idempotent.

Database commit checks reviewed revisions, content hashes and candidate identities
again inside `BEGIN IMMEDIATE`. Changed records invalidate the preview. Restore
advances replacement revisions instead of resetting them. Every selected row
is committed in one transaction; errors or cancellation before commit roll back
all changes. The UI waits for cleanup when closing. If an atomic save or commit
has already completed, it reports completion rather than claiming a rollback.

The native library browser pages records, edits album/track metadata, and can
apply metadata to a compatible currently loaded disc. Editing never changes
stored geometry. It checks the reviewed content hash before saving.

Search, batch provider review, deletion, native backup/restore and CSV/text export
are described in [Library management](LIBRARY.md). Restore replaces saved records
atomically and clears pending queries; it never changes audio files or profiles.

## Transient EAC import

Profile input supports verified complete EACV1000/EACV1300 `.cfg` files and public
typed `.cfd`, `.cfe`, `.cfw`, `.cfc` layouts. Partial profiles update only selected
supported settings; other native values remain unchanged. Native CFG files can
also be imported. Save creates a named native profile; loading it is a separate
explicit action. Imported paths and command lines remain inert text.

Drive records become reviewable native presets. Ambiguous typed-profile source
names require a choice. Imported native device assignments are cleared at this
boundary too. No drive is matched by name, prefix, index or saved Windows path:
the review assigns a preset to the selected drive only when the user chooses it
as the destination.

Malformed/truncated structures fail the import. Invalid individual preference
values are omitted with a note. Unsupported fields are visible in the review,
then discarded. These include legacy/runtime storage, Windows codecs and device
commands, credentials, unsupported editor presets, and plugin exclusions.
Normalization amplitudes are converted to EAC's displayed whole percentage;
raw amplitudes are discarded. Filename templates remain literal. Recognized FLAC
levels and LAME settings become typed native output presets; unknown encoder
arguments are reported and omitted. Legacy command templates are discarded.
Paths are retained for review on the destination computer, never run by import.

Database input supports unencrypted SQLCE 3.5/3.5 SP2 EAC libraries. `CDData`
becomes native album/track metadata and `CDQueue` becomes incomplete or
geometry-only library records. It does not enqueue work. Metadata preserves the
modern split track fields, using legacy combined text only when the modern title
is missing. Conductor, ensemble, publisher, extended text, external IDs and
artwork are retained. Literal U+E001 cannot be distinguished from EAC's apostrophe
escape; review reports that ambiguity when it occurs.

The paired CRC values import directly as Copy and Test results, in that order.
They retain their numeric values, purpose and EAC origin. Zero values are
preserved with unknown result presence because EAC also uses zero as an empty
slot. Neither coverage nor the historical zero-sample policy is stored in the
source database; those fields remain unknown and prevent automatic comparison
with a new extraction. No packed CRC strings are retained.

Lyrics, service revision/cover URL, compressed-file caches and pending encoding
jobs are omitted with notes when populated. No legacy state is archived to
support a future export. This is import of supported native information, not a
lossless round-trip of every EAC preference or SQL column.

The native SQLCE reader runs only in a child process, after resource limits are
applied. The parent supplies a private read-only copy, parses bounded native
JSON records, and removes the entire temporary directory before review. Closing
or cancelling also kills/reaps the child and removes staging. Inputs are limited
to 256 MiB, output to 256 MiB, rows to 50,000, and LOBs to 32 MiB. Wall/CPU time
is limited to 120 seconds. Linux uses an address-space limit; Windows uses a Job
Object; the parent also polls resident memory against 2 GiB. macOS relies on
that polling rather than an immediate OS address-space cap. This provides fault
containment and resource bounds, not a security sandbox for arbitrary native
code.

## Validation

The SQLCE reader is a separately licensed MIT dependency, pinned through the
`vendor/sqlce` Git submodule. Import policy and bounds fixes are described in
[`vendor/sqlce/OPENAUDIOCOPY.md`](../vendor/sqlce/OPENAUDIOCOPY.md).

Synthetic profile fixtures and their checksum manifest live in
[`tests/fixtures/eac`](../tests/fixtures/eac). Tests cover CFG round trips,
malformed input, selective imports, device review, conflicts, repeated imports,
stale previews, rollback, worker cleanup and checksum preservation. Qt workflows
run offscreen. No personal database or profile is required by the test suite.

Native extraction now appends Test and Copy checksum history without replacing
saved metadata. Coverage completeness prevents padded audio from
establishing historical matches. See [Test & Copy](TEST_COPY.md).

## Current native records

Saved extractions and the encoding queue use the same closed record codec.
Every serialized dataclass must contain exactly its current fields. Missing
fields are not supplied from constructor defaults. Disc projects, writer
calibration receipts, checksum records and output presets apply the same rule.
New in-memory objects and partial preference overrides can still use their
ordinary defaults.

Library, extraction and encoding databases initialize their full schema only
when empty. Existing databases must match the current tables, constraints and
indexes; opening a partial older schema does not create its missing tables.
There are no migration readers or aliases for earlier development records.
