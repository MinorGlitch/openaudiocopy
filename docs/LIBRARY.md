# Library management and batch metadata lookup

**Database → Browse Database** opens saved disc information without requiring a
CD. Search artists, album/track titles and identifiers; filter missing metadata,
missing artwork or records with the same disc layout. Pages contain at most 200
summaries and do not load artwork. Multiple rows can be selected for lookup,
export or deletion.

The same layout can belong to different releases. The matching-layout filter
helps review these records; it does not merge or delete them automatically.
Deleting requires confirmation and removes the selected metadata, checksum history
and pending queries. Audio files are never deleted. Edit and Apply to current disc
retain their existing behavior; applying requires a compatible loaded disc.

## Batch lookup

Select saved discs and choose **Look up selected**, select a provider, then queue
them. **Metadata queries** reopens the queue; **Database → Process Batch Metadata Queries**
also opens it without an inserted disc. MusicBrainz, AccurateRip, CUETools DB,
GNUDB and GD3 reuse the same adapters, HTTP cache, request pacing and credentials
as single-disc lookup. Service contact/account requirements still apply.

**Run pending** processes requests sequentially. Stop or close cancels the current
request; it remains pending and can be run again after restarting. Finished
queries retain their results until removed or applied. A second process cannot
run the same library's queue concurrently. A process crash releases the OS lock.
No password is stored in the queue.

**Review** opens the existing release chooser and field/artwork review. Each
record needs an explicit Apply, including a result with only one candidate.
Lookup alone never overwrites saved information. Another edit after queuing or
during review invalidates that review; refresh the disc in the browser and queue
it again. Applying preserves track positions, durations and checksum history.

Provider disc IDs require saved track starts, continuous audio-track numbering
and an audio lead-out. The application does not invent missing positions from
track lengths. Records without sufficient positions remain editable/exportable;
lookup explains that the CD must be inserted. Separate audio regions also need
the inserted disc's full layout.

## Backup, restore and export

**Back up** creates a consistent native SQLite snapshot, including artwork and
checksum history, through SQLite's backup API. A temporary file replaces the
destination only when complete. Do not choose the active library as a destination.

**Restore** replaces all saved disc records after confirmation. The source backup
is read-only. Its format, integrity, references and reconstructed record hashes
are checked, and replacement occurs in one transaction. Cancellation or failure
rolls back the replacement. Restore clears current pending queries; saved provider
responses in a backup are not replayed as active jobs. Profiles, drive settings,
audio files and the currently loaded disc are not changed.

Restore advances the replaced records' revisions. An open import review must be
refreshed before committing changes to those records. Import also checks the
reviewed content, so restoring through an empty library cannot make changed
metadata appear current merely by reusing a revision number.

**Export selected** writes UTF-8 CSV or plain text. CSV has one row per track,
with separate JSON arrays for ordered album and track tags so repeated values and
line breaks survive. This is an information export, not a restorable backup.
The Database menu can also export the current disc's information. Its **DB Text
File…** commands write EAC's database export lines for the loaded disc or, under
**Export Whole Database To**, for every saved disc; see
[Database Options](METADATA.md#export).

## Implementation

- `library/query.py` owns filtering, paging and stale-selection-safe deletion.
- `library/lookups.py` stores jobs and commits reviewed results against the
  original record hash. A requeued job has a new ID, so a late result cannot
  complete its replacement.
- `application/metadata_batch.py` orchestrates the existing provider services;
  `library_layout.py` validates saved positions for lookup.
- `application/library_files.py` handles transactional restore and streamed
  backup/export. Each operation owns its SQLite connections on its worker.
- Qt dialogs select actions and display results. Searches, record loading,
  provider requests and file/database writes run outside the UI thread.

The library schema remains version 1 during early development. The
`metadata_queries` table is part of that schema; it references saved discs and
cascades on deletion. Responses are bounded to 16 MiB each. Paging never decodes
them; only the selected review loads its response.

## Offline exercise and checks

Choose the virtual condition **Library with incomplete metadata and alternate
releases**, then open Browse Database. It seeds an isolated saved collection with
incomplete records, alternate releases and one imported record without positions.
Every bundled album's frozen metadata responses are available through the closed
demo transport. All five providers can run without a physical drive or network.
Reopening the workspace retains edits and pending jobs.

`tests/library/` covers query paging over 2,201 discs, Unicode/literal searches,
duplicate review, stale deletion/apply, cancellation and restart, all five offline
providers, repeated tags, artwork, checksum history, backup validation, rollback,
file replacement and the actual Qt browse/queue/review flow.

The expanded milestone run passed 421 tests. After the final demo-response
adjustment, all 270 library/metadata tests passed again. Ruff, formatting and
Pyrefly passed. Two independent reviews exercised storage and Qt workflows;
their findings were fixed and rechecked. Runtime checks were performed on macOS.
