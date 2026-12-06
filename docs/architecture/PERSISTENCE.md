# Native persistence and one-way import

The application owns two formats: UTF-8 INI `.cfg` profiles and a SQLite library.
Qt does not define either format. EAC decoding ends at the import boundary. The
rest of the application sees validated native preferences and disc records.
OAC has no EAC exporter, retained legacy blob or compatibility database, and no
migration from this project's early QSettings prototype.

Unfinished extraction jobs use a separate private SQLite catalog. It stores their
native plans and results. Working files stay on the output volume. The profile
and library schemas are unaffected. See
[Saved extractions](../extraction/RESUMABLE_EXTRACTION.md).

The working catalogs hold state that only matters until a job is finished: saved
extractions, their output replacements, the Compression Queue and the saved-rips
list. None of them is migrated. `persistence/schema.py` opens them with
`open_database`. When a file's table layout differs from the current one, or the
file is not a database, `open_database` renames it to
`<name>.set-aside-<date>-<time>.sqlite3` beside it and creates an empty catalog
in its place. The application tells the user. A locked or unwritable file is
still an error.

`RecordCodec` writes the records inside these catalogs. It computes a
fingerprint of the fields and types of the classes it stores. Two parts of OAC
use the fingerprint:

- **Saved extractions** store the fingerprint with every record and list a
  record of another format as unreadable; see
  [Saved extractions](../extraction/RESUMABLE_EXTRACTION.md#extractions-saved-by-another-version).
- **The queue's catalogs** (`encoding.sqlite3`, an extraction's private
  `encodings.sqlite3`, the publication journal and the saved-rips list) carry
  the first 28 bits of the fingerprint as SQLite's `user_version`. OAC sets
  aside, as a whole, a catalog with another stamp or none that holds queued
  tasks, attempts, validations, loudness results or batches. It keeps and
  stamps a catalog that holds only plain documents, such as a publication
  journal or the saved-rips list, so a change to the request classes does not
  lose it. `tests/encoding/test_catalog_format.py` covers both cases.

When OAC sets aside a saved extraction's private encoding queue, that
extraction's encoding cannot be resumed. Resume reports that its saved encoding
tasks are incomplete. The library is not a working catalog. OAC refuses a
library with another layout and never replaces it.

Each workspace also saves `track-numbering.json`, containing the final displayed
audio track number of its most recently loaded disc. The workspace service owns
this history. Normal and virtual workspaces use separate files. Updates use the
existing atomic file replacement helper. The current disc's and preceding disc's
numbers stay in memory so edits and repeated button clicks cannot advance the
sequence by accident. At the next application session, the saved number becomes
the predecessor for the first loaded disc. Invalid or unwritable history turns
off automatic continuation. Extraction still runs, and OAC leaves a damaged file
in place.

## Profile schema, version 1

[`preferences/schema.py`](../../src/openaudiocopy/preferences/schema.py) defines
setting names, types, choices and ranges. Values are strings, booleans, integers
or finite decimal numbers. Enum values are semantic names, such as `secure`,
`high`, `custom` and `specified`. They are never UI indexes.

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

This is a valid abbreviated file. Missing settings use the native schema
defaults. The writer emits all general settings explicitly. Drive sections
contain only the settings belonging to that preset. An optional `device_id` in
the section header assigns the preset to one drive. Its value is the drive's
hardware identity as sorted JSON: model, firmware, transport and connection. A
drive name alone never assigns a preset to hardware. Offsets are counts of
signed stereo PCM sample frames.

As in EAC, a profile carries the Drive Options of the drive it was saved with.
Save Profile stores the selected drive's current values as its preset. That
replaces the drive's earlier preset and keeps the presets of other drives. Load
Profile writes every assigned preset into its drive's records together. It
writes the drive's own Drive Options values, its read offset, its gap settings,
and the feature choices kept with its detection when the drive has one. A read
offset that differs from the drive's saved offset becomes a manual offset. An
equal one keeps its source. The drive need not be connected. See
`application/drive_presets.py`.

Ordered `[output.0]` through `[output.15]` sections hold typed codec presets with
unique identifiers. An empty `executable` selects the bundled runtime. FLAC has
an integer compression level from 0 to 8. Native MP3 settings preserve bitrate
mode, bitrate and quality for future integration. `folder` is an additional
preset's folder template, or null to write in the album folder. A preset saved
without it has none. This model has no legacy encoder scheme or command
template. A file with no output sections has an empty preset list. Native import
preserves every preset field, including disabled state, unless the user
unchecks output-preset import.

Settings are grouped under extraction, general, tools, normalization, naming,
replacements, catalog, directories, write, drive, waveform, encoding, tags,
metadata and editor sections. Nested groups use dots. Current settings are in
`current.cfg` and saved profiles in `profiles/<name>.cfg`, both under Qt's
application configuration path.

The `[general]` section also stores `theme` (`"native"` or `"stock"`) and
`appearance` (`"auto"`, `"light"` or `"dark"`). Defaults are `"native"` and
`"auto"`. These are native application preferences, and EAC imports do not
supply them. Normal CFG saving and profile loading include them.

The `[shortcuts]` section holds one value per menu command, in `main`,
`editor` and `layout` groups: `default`, empty for no key, or the user's
keys. See [keyboard shortcuts](../ui/KEYBOARD_SHORTCUTS.md).

The reader disables interpolation, so `%` templates remain literal. The writer
quotes strings using JSON escapes to preserve Unicode, spaces, quotes and
newlines. Booleans are `true` or `false`. The reader rejects duplicate options,
unknown keys, invalid ranges, `DEFAULT` overrides and unknown versions. A file
may be at most 2 MiB. A write validates first, flushes a temporary file and then
atomically replaces the destination. A failed save leaves the active settings
snapshot unchanged.

Profile names use cross-platform filename rules. OAC rejects case-only
collisions and symlink destinations. Import preview records a destination hash
and checks it again before an approved overwrite. The check detects ordinary
edits made in between. It is not a filesystem transaction across unrelated
writer processes.

Models and serialization:
[`model.py`](../../src/openaudiocopy/preferences/model.py),
[`cfg.py`](../../src/openaudiocopy/preferences/cfg.py),
[`store.py`](../../src/openaudiocopy/preferences/store.py).

### Current settings

The settings editor only offers active configuration. Encoder settings, tags,
artwork and worker count belong to Output Presets. Metadata connections belong
to the selected provider. All output presets share the filename templates.
Portable filename sanitizing is automatic. Audio comparison is always exact and
recording buffers are bounded, so OAC has no equivalent of the old EAC exactness
or memory-management toggles.

Native profiles contain only current settings. When OAC loads or imports a
profile, it leaves out and logs any field that a later version removed. Nothing
reads that field, and the next save no longer writes it. An older `current.cfg`
therefore still starts the app with every other setting kept. OAC still rejects
code that sets an unknown field. There is no retired-field reader or migration
path. Output presets require all current serialized fields. EAC imports map
supported external options to current settings and report unsupported options.
They store no inactive native fields.

Import keeps two EAC values that still apply: the encoder-worker count and the
CDDB email. It maps them to `encoding/workers` and `metadata/gnudb/email`. The
original files stay unchanged, and the profile needs no version bump or
migration chain.

The `[network.proxy]` section holds the proxy server, port, authentication
switch, username and password. `[metadata.gd3]` holds the GD3 username,
password and `eac_subscription` (EAC compatibility mode). **Both passwords are
stored as plain text** in `current.cfg`. If one is empty, OAC asks for it once
per session. Named profiles leave out these four account fields
(`Field.account`). Loading a profile, or the defaults, keeps the current account
fields, so a shared profile carries no credentials. `[database]` `export_line`
holds the database export line. See
[Database Options](../metadata/METADATA.md#database-options).

Drive Options values saved for one drive are in `drive-settings/<identity>.cfg`,
beside `drive-offsets`, `drive-gaps` and `writer-offsets`, keyed the same way by
model, firmware, transport and connection. Each file holds only the drive's own
values. The general `drive/*` preferences are the defaults for drives without
them. OAC renames a record it cannot read to `.unreadable`, and that drive uses
the general values. When OAC reads a record, it drops any value that a later
version no longer keeps per drive.

Saved CD-R types (CD Layout Editor → Test CD-R Capacity) are an
`openaudiocopy-cdr-types` JSON document, `cdr-types.json`, beside the drive and
writer offsets. Each type has a name, manufacturer, nominal and overburn
capacity in sectors and the ATIP lead-in (empty for types imported from EAC).
When the next type is saved, OAC renames a file it cannot read to
`cdr-types.unreadable.json` and does not convert it. The virtual workspace keeps
its own file.

## Library schema, version 1

[`library/schema.py`](../../src/openaudiocopy/library/schema.py) defines the
database schema. SQLite's application ID is `0x4F414343`. OAC enables foreign
keys on every connection. Each operation owns its connection, so Qt and worker
threads never share one. OAC rejects unknown schema versions and foreign
databases and does not convert them. During early development, version 1
defines the current schema directly. There is no migration chain for earlier
development layouts. OAC leaves incompatible databases untouched.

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
nullable. Year stays text to permit partial dates. Numbering is positive when
present. `various_artists` distinguishes unknown from true and false.

Track starts and disc lead-out use signed CD logical sector addresses. Duration
is a positive sector count. One sector is 1/75 second, or 588 stereo sample
frames. Import converts EAC's absolute frame offsets by subtracting 150. Missing
positions stay null. Imported database records have logical track ordinals.
`track_number_start` is a display and tag preference and never shifts geometry.
An archived record does not confirm the geometry of a physical medium.

`toc_hash` describes complete, contiguous track numbering, all start positions,
and lead-out. OAC does not compute it for incomplete records. It is indexed but
not unique, because different metadata editions can share geometry.
`content_hash` includes metadata, tracks, ordered tags, external IDs and artwork
hashes. It excludes the native UUID and timestamps. It detects exact repeats.
These hashes are internal storage keys and play no part in AccurateRip or CTDB
verification.

Checksum history uses the same `ChecksumResult` type as extraction jobs.
`run_id` links a computed result to its extraction manifest. Imported history
gets no made-up run ID. Coverage records the disc TOC fingerprint, start frame,
frame count, read offset and processing recipe. Missing historical coverage
remains null. Coverage completeness is nullable. True means all requested
samples were available, false means padding was required, and null means
unknown. Matching requires explicitly complete coverage, equal known
definitions and coverage, and confirmed result presence. A match shows that the
checksums are equal. It says nothing about accuracy. See
[checksum definitions and EAC references](../verification/EAC_CHECKSUMS.md).

The native model validates text and geometry before writing and after reading.
It allows at most 99 tracks, one million characters per text field and 32 MiB
per artwork. Nullable metadata and empty text remain distinguishable on
round-trip. The library stores artwork bytes unchanged. See
[`library/model.py`](../../src/openaudiocopy/library/model.py).

## Review and commit

An exact content match is a repeat. Otherwise a unique complete TOC can identify
a merge target. An external ID alone, multiple editions sharing a TOC, or
conflicting incoming rows require the user to choose separate or skip.
Previously imported exact editions remain repeats even when their IDs and
geometry overlap.

The default merge fills missing information and preserves existing nonempty
values. Users can choose imported information, keep a separate edition, or skip.
The imported-information choice replaces supplied fields and preserves fields
absent from the import. Import combines identifiers and artwork and removes
duplicate content. Review lists conflicting nonempty album and track values.
Both merge modes combine checksum history. New history never erases older
results. Its fingerprints make repeated imports idempotent.

Database commit checks reviewed revisions, content hashes and candidate identities
again inside `BEGIN IMMEDIATE`. Changed records invalidate the preview. Restore
advances replacement revisions and never resets them. One transaction commits
every selected row. Errors or cancellation before commit roll back all changes.
The UI waits for cleanup when closing. If an atomic save or commit has already
completed, the UI reports completion and does not claim a rollback.

The native library browser pages records, edits album/track metadata, and can
apply metadata to a compatible currently loaded disc. Editing never changes
stored geometry. It checks the reviewed content hash before saving.

[Library management](../metadata/LIBRARY.md) describes search, batch provider
review, deletion, native backup and restore, and CSV and text export. Restore
replaces saved records atomically and clears pending queries. It never changes
audio files or profiles.

## Transient EAC import

Profile input supports verified complete EACV1000/EACV1300 `.cfg` files and public
typed `.cfd`, `.cfe`, `.cfw`, `.cfc` layouts. Partial profiles update only the
selected supported settings. Other native values stay unchanged. Native CFG
files can also be imported. Save creates a named native profile. Loading it is a
separate explicit action. Imported paths and command lines remain inert text.

Drive records become reviewable native presets. Ambiguous typed-profile source
names require a choice. Import also clears the device assignments in imported
native profiles. The review
assigns a preset to the selected drive only when the user chooses that drive as
the destination. It never matches a drive by name, prefix, index or saved
Windows path.

Malformed or truncated structures fail the import. Import omits an invalid
individual preference value and adds a note. The review shows unsupported
fields, and import then discards them. These include legacy and runtime storage,
Windows codecs and device commands, credentials, unsupported editor presets, and
plugin exclusions. Import converts normalization amplitudes to EAC's displayed
whole percentage and discards the raw amplitudes. Filename templates remain
literal. Recognized FLAC levels and LAME settings become typed native output
presets. Import reports and omits unknown encoder arguments. It discards legacy
command templates. It keeps paths for review on the destination computer and
never runs them.

Database input supports unencrypted SQLCE 3.5/3.5 SP2 EAC libraries. `CDData`
becomes native album and track metadata. `CDQueue` becomes incomplete or
geometry-only library records and enqueues no work. Import keeps the modern
split track fields and uses legacy combined text only when the modern title is
missing. It keeps conductor, ensemble, publisher, extended text, external IDs
and artwork. A literal U+E001 cannot be told apart from EAC's apostrophe escape.
The review reports that ambiguity when it occurs.

The paired CRC values import directly as Copy and Test results, in that order.
They retain their numeric values, purpose and EAC origin. Import keeps zero
values with unknown result presence, because EAC also uses zero for an empty
slot. The source database stores neither coverage nor the historical
zero-sample policy. Those fields stay unknown, which prevents automatic
comparison with a new extraction. Import does not keep packed CRC strings.

When lyrics, the service revision and cover URL, compressed-file caches or
pending encoding jobs are populated, import omits them and adds notes. Import
archives no legacy state for a future export. It covers the supported native
information only and is not a lossless round-trip of every EAC preference or
SQL column.

The native SQLCE reader runs only in a child process, once resource limits are
in place. The parent supplies a private read-only copy, parses bounded native
JSON records, and removes the entire temporary directory before review. Closing
or cancelling also kills and reaps the child and removes staging. The limits are
256 MiB of input, 256 MiB of output, 50,000 rows and 32 MiB per LOB. Wall and
CPU time are limited to 120 seconds. Linux uses an address-space limit. Windows
uses a Job Object. The parent also polls resident memory against 2 GiB. macOS
relies on that polling alone and has no immediate OS address-space cap. The
child process contains faults and bounds resources. It is not a security
sandbox for arbitrary native code.

## Validation

The SQLCE reader is a separately licensed MIT dependency, pinned through the
`vendor/sqlce` Git submodule.
[`vendor/sqlce/OPENAUDIOCOPY.md`](../../vendor/sqlce/OPENAUDIOCOPY.md)
describes the import policy and bounds fixes.

Synthetic profile fixtures and their checksum manifest are in
[`tests/fixtures/eac`](../../tests/fixtures/eac). Tests cover CFG round trips,
malformed input, selective imports, device review, conflicts, repeated imports,
stale previews, rollback, worker cleanup and checksum preservation. Qt workflows
run offscreen. The test suite needs no personal database or profile.

Native extraction now appends Test and Copy checksum history and leaves saved
metadata unchanged. Coverage completeness prevents padded audio from
establishing historical matches. See [Test & Copy](../extraction/TEST_COPY.md).

## Current native records

Saved extractions and the encoding queue use the same closed record codec.
Every serialized dataclass must contain exactly its current fields. The codec
never fills a missing field from a constructor default. Disc projects, writer
calibration receipts, checksum records and output presets follow the same rule.
New in-memory objects and partial preference overrides can still use their
ordinary defaults.

Library, extraction and encoding databases initialize their full schema only
when empty. Existing databases must match the current tables, constraints and
indexes. Opening a partial older schema does not create its missing tables.
There are no migration readers or aliases for earlier development records.
