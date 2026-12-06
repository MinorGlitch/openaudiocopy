# Saved extractions

Reading a disc is never resumed. An extraction that is cancelled, fails or is
interrupted while reading must be started again, as in EAC. Only the work that
follows complete reads can be finished later: encoding, publication of the
output files, cleanup of working files and the library update.

Open **Tools → Saved Extractions** to see extractions that did not finish. The list
shows the album, its state and the disk space used by its working files.

- **Resume** is available when encoding, publication, cleanup or the library
  update is unfinished. It needs no disc and does not open the drive.
- **Keep finished files** is available while encoding is unfinished. It moves
  the files that were written and checked to the album folder, with the log
  and manifest of the stopped run, and gives up the encoding that is left.
  OAC removes the working folder, and the extraction can no longer be resumed.
- **View results** opens the report of what was read and written.
- **Discard working files** removes the private working folder. Published
  audio, logs and manifests stay in place. OAC refuses it while publication is
  unfinished.

An extraction that stopped before it was complete and has nothing left to finish
can only be viewed and discarded. Extract the disc again to get the missing audio.

At startup the app finishes interrupted publication, cleanup and library updates
itself. It does not start encoders or drive reads.

## Extractions saved by another version

A saved extraction holds its whole plan and result, so only a version whose data
model has the same shape can read it. There are no migrations. An
extraction this version cannot read is listed as **Saved by another version**
with its album, the date it was saved and its working folder.

- It cannot be resumed or viewed. **Discard working files** removes its working
  folder and the entry; files already in the output folder stay.
- If its output files were being replaced when it was saved, startup finishes
  that replacement first, because the replacement does not depend on the
  record. Until then OAC refuses Discard, because the working folder holds what
  completes or undoes the replacement.
- Other saved extractions are unaffected, and startup is never blocked.

OAC renames a whole catalog whose table layout this version does not know, or a
file that is no database, to `<name>.set-aside-<date>-<time>.sqlite3` in the
same folder, and creates a new catalog. A status-bar notice names the renamed
files. Working folders such a catalog referred to stay where they are, as
`.oac-extraction-<job id>` in their output folders.

## What can be finished

| Saved state | Cause | Resume |
| --- | --- | --- |
| Interrupted | The process ended before reading and encoding returned a result | No |
| Stopped | The extraction was cancelled or failed | Only when encoding is unfinished |
| Finishing outputs | Publication was prepared but not committed | Yes |
| Finishing cleanup | Outputs are published; working files remain | Yes |
| Saving library results | Outputs are published; the library update failed | Yes |

Encoding is unfinished when every planned read pass completed, every planned
encoder task was submitted and recorded, and the only failure is an encoder or
encoded-output failure. Kept WAV files have no CUE sheet or playlist of their
own to wait for. Resume then checks the retained PCM against its saved digest,
retries the unfinished encoder tasks from it and publishes the complete set.
Resume leaves the Test and Copy results unchanged.

An extraction is published once. While encoding is unfinished, nothing from it
is in the album folder. Finished WAV files, CUE sheets, the log and the manifest
stay in the working folder until encoding is resumed and finishes, or until
**Keep finished files** publishes what exists. A Resume that fails again leaves
the extraction in the same state.

An extraction cancelled or terminated while its encoders were still running has no
recorded encoder results, so it is not in that state and must be started again.

## Responsibilities

- `application/extraction_tasks` owns every application extraction lifecycle:
  preparation, the saved plan, final publication, reports, history and cleanup.
  Qt and headless callers use the same service. Completion events are sent only
  after publication is committed.
- The task record is saved when the extraction starts, when reading and encoding
  return their result, and at each publication and cleanup step. Nothing is saved
  during reading.
- Encoding uses the ordinary encoder batch and validators. The saved extraction
  owns its private durable queue and temporary outputs. The separate Compression
  Queue owns standalone conversion, split, tag and repair jobs.
- Final files use the durable replacement journal in `outputs/replacement.py`.

Each saved record carries the fingerprint of its format. `RecordCodec` computes
it as a hash of the fields and types of every class the record contains and of
their enum values. A change to any of those classes changes the fingerprint,
with no version number to maintain. Beside the record the catalog stores, in
plain columns, the album title, state, working folder with its device and
inode, publication identifier and time of saving. These columns let OAC show an
unreadable record and remove its folder safely. A record with the
current fingerprint that still fails to decode is treated the same way.

The private SQLite catalog is stored beside the workspace's other native state.
Headless callers without a workspace catalog use `.oac-extractions` in their
destination. The catalog holds an instance lock for its lifetime, and one
operation guard covers start, resume, discard and reconciliation. Virtual and
physical workspaces have separate catalogs. Plans and results use a closed typed
JSON codec, so stored names cannot cause imports. Artwork is stored once by
hash. The catalog is independent of the public library schema and the profile
version.

The desktop's `WorkspaceServices` owns each workspace's catalog and standalone
encoding queue. Startup reconciliation waits for other workspace work, and
shutdown cancels workers before closing any catalog or queue.

Working files are kept in `.oac-extraction-<job id>` on the output volume. Each
extraction has one published output set, with no revisions the user can see.

## Interruptions and validation

Publication is recorded before final links are changed. A restart can finish that
publication without repeating the read. Pending publication keeps a candidate
result separately from the last committed result, so a failed registration or
commit cannot replace the committed output list. Cleanup has its own saved
state, so a cleanup error cannot turn a successful extraction into a failed one.

Resume and cleanup check that the working folder is the one the task created and
that every published file still has its recorded hash. A changed or missing file
stops the operation and leaves the saved extraction in place.

The plan keeps the original library record. A library write failure appears in
the results and the saved report, and successful audio output stays
successful. Startup retries that update separately. An unavailable output volume
affects only its own saved extraction.

## Validation and virtual use

Saved Extractions uses the same service in a virtual workspace. Start an
extraction of a short test album, cancel during a read and open **Tools → Saved
Extractions**. The entry can be viewed and discarded, and **Resume** is disabled.

`tests/extraction_tasks/test_restart.py` terminates the process while reading, at the
publication record, after an output link and during cleanup.
`tests/extraction_tasks/test_application_encoding_review.py` and
`tests/encoding/test_restart_batches.py` finish failed encoder and CUE work
without a drive. `tests/extraction_tasks/test_restart_workflow_review.py` covers an
unavailable working folder and a failed library update. Operating-system crashes
and power loss still require hardware validation.
