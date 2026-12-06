# Library management and batch metadata lookup

**Database → Browse Database** opens saved disc information without requiring a
CD. Search artists, album/track titles and identifiers. Filter for missing
metadata, missing artwork or records with the same disc layout. Pages contain at
most 200 summaries and do not load artwork. Select several rows to look them up,
export them or delete them.

The same layout can belong to different releases. The matching-layout filter
lists these records for review. It never merges or deletes them automatically.
Deleting requires confirmation and removes the selected metadata, checksum
history and pending queries. Deletion never touches audio files. Edit and Apply
to current disc keep their existing behavior. Applying requires a compatible
loaded disc.

## Batch lookup

Select saved discs and choose **Look up selected**, select a provider, then queue
them. **Metadata queries** reopens the queue.
**Database → Process Batch Metadata Queries** also opens it without an inserted
disc. MusicBrainz, AccurateRip, CUETools DB, GNUDB and GD3 use the same
adapters, HTTP cache, request pacing and credentials as single-disc lookup.
Service contact/account requirements still apply.

**Run pending** processes requests sequentially. Stop or close cancels the
current request. That request stays pending and can run again after a restart.
Finished queries keep their results until the user removes or applies them. A
second process cannot run the same library's queue concurrently. A process crash
releases the OS lock. The queue stores no password.

**Review** opens the existing release chooser and field/artwork review. Each
record needs an explicit Apply, including a result with only one candidate.
Lookup alone never overwrites saved information. Another edit after queuing or
during review invalidates that review. Refresh the disc in the browser and queue
it again. Applying keeps track positions, durations and checksum history.

Provider disc IDs require saved track starts, continuous audio-track numbering
and an audio lead-out. The application never derives missing positions from
track lengths. Records without enough positions stay editable and exportable.
For those records, lookup explains that the CD must be inserted. Separate audio
regions also need the inserted disc's full layout.

## Backup, restore and export

**Back up** creates a consistent native SQLite snapshot, including artwork and
checksum history, through SQLite's backup API. OAC writes a temporary file and
replaces the destination only when that file is complete. Do not choose the
active library as a destination.

**Restore** replaces all saved disc records after confirmation. Restore opens the
source backup read-only. It checks the backup's format, integrity, references and
reconstructed record hashes, and replaces the records in one transaction.
Cancellation or failure rolls back the replacement. Restore clears current
pending queries. Saved provider responses in a backup do not become active jobs.
Restore leaves profiles, drive settings, audio files and the currently loaded
disc unchanged.

Restore advances the replaced records' revisions. Refresh an open import review
before committing changes to those records. Import also checks the reviewed
content, so restoring through an empty library cannot make changed metadata look
current just by reusing a revision number.

**Export selected** writes UTF-8 CSV or plain text. CSV has one row per track,
with separate JSON arrays for ordered album and track tags so repeated values and
line breaks survive. This export cannot be restored as a backup. The Database
menu can also export the current disc's information. Its **DB Text File…**
commands write EAC's database export lines for the loaded disc or, under
**Export Whole Database To**, for every saved disc. See
[Database Options](METADATA.md#export).

## Implementation

- `library/query.py` owns filtering, paging and stale-selection-safe deletion.
- `library/lookups.py` stores jobs and commits reviewed results against the
  original record hash. A requeued job has a new ID, so a late result cannot
  complete its replacement.
- `application/metadata_batch.py` coordinates the existing provider services.
  `library_layout.py` validates saved positions for lookup.
- `application/library_files.py` handles transactional restore and streamed
  backup/export. Each operation owns its SQLite connections on its worker.
- Qt dialogs select actions and display results. Searches, record loading,
  provider requests and file/database writes run outside the UI thread.

The library schema stays at version 1 during early development. The
`metadata_queries` table is part of that schema. It references saved discs and
cascades on deletion. Each stored response is at most 16 MiB. Paging never
decodes responses. Only the selected review loads its response.

## Offline exercise and checks

Choose the virtual condition **Library with incomplete metadata and alternate
releases**, then open Browse Database. The condition fills an isolated saved
collection with incomplete records, alternate releases and one imported record
without positions. Every bundled album's frozen metadata responses are available
through the closed demo transport. All five providers can run without a physical drive or network.
Reopening the workspace keeps edits and pending jobs.

`tests/library/` covers query paging over 2,201 discs, Unicode/literal searches,
duplicate review, stale deletion/apply, cancellation and restart, all five offline
providers, repeated tags, artwork, checksum history, backup validation, rollback,
file replacement and the actual Qt browse/queue/review flow.

The expanded milestone run passed 421 tests. After the final demo-response
adjustment, all 270 library/metadata tests passed again. Ruff, formatting and
Pyrefly passed. Two independent reviews tested storage and Qt workflows. Their
findings were fixed and rechecked. The runtime checks ran on macOS.
