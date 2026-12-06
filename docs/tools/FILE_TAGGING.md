# Batch tag editing and renaming

Open **Tools → Edit Tags and Filenames…** and select FLAC, MP3, ALAC or Opus
files. The command works without an inserted disc. Background workers scan the
files, decode artwork, prepare changes and write files. Cancel waits for those
workers to stop.

Select one or more rows, choose a field, and choose **Replace values** or
**Remove field**. Each separate value has its own entry in the value list.
Select an entry to edit its text, including embedded line breaks. **Add value**
and **Remove value** change the list and do not treat newlines as separators.
**Set field for selected files** records that change in the pending batch.
**Keep existing values** removes a pending change to that field. When the
selected files have different values, the editor never replaces them
automatically. Unknown text fields appear in the field list, and the user can
enter a new field name. Leading and trailing spaces remain part of a field
name, so the user can view, replace or remove `ALBUM` and `ALBUM `
independently.

**Edit selected files' artwork…** starts with the first selected file's
pictures. It shows every picture with its type and description. **Use artwork**
replaces the artwork list in all selected files. Cancel leaves the list
untouched. Removing every picture is an explicit artwork removal. Untouched
pictures keep their original bytes and container details, including pictures
the preview cannot display. New images go through the same bounded image reader
as other output workflows. The dialog checks the combined image-data limit
before it adds an image and before it accepts the list. After a validation
error the dialog stays open for correction. Cancelling restores the parent
controls and applies no changes.

Enable **Rename files using tags** to use the existing folder and filename
templates. The proposed names use the pending metadata changes. An empty root
keeps each file in its current directory, with any requested album folders
below it. OAC joins repeated values for display and naming only, and never
writes the joined text back as a tag. Review shows complete destination paths
and the changes for each file.

Choose **Include CUE sheets…** when renaming audio that a CUE references. OAC
updates only the sheets the user selects. It changes their FILE references and
keeps encoding, line endings, comments, metadata and indices intact. Review
honors Unicode byte-order marks. Without one, it tests UTF-8, Windows-1251 and
Windows-1252 against the referenced files. Every FILE reference must resolve. A
missing reference or an ambiguous encoding stops review before any rename. To
continue, correct the references or save the CUE as UTF-8 with a BOM, then
review again. Review matches references by filesystem identity. On a filesystem
that accepts alternate case or Unicode spelling, such a reference still follows
the renamed file. Distinct files on case-sensitive volumes remain distinct.
Moving a FLAC into another folder also adjusts its relative linked-artwork URIs
so they keep their original targets, and review reports those adjustments. OAC
does not fetch, move or copy the pictures, and absolute URIs stay unchanged. OAC
does not rewrite other sidecars, playlists, extraction logs or database records.

**Review changes** checks the batch and displays warnings. Changing an edit or
a naming setting invalidates that review. **Apply reviewed changes** stages and
checks every changed file before it publishes the batch. The results report
updated files, unchanged files, cancellation, failure and cleanup warnings
separately.

## Preservation and file safety

This command never encodes or decodes the compressed audio. FLAC and MP3
metadata changes copy the audio tail unchanged and verify it with SHA-256. M4A
and Ogg edits may move or repaginate audio, so the job compares the compressed
packets before and after editing. Opus also keeps its header gain and timing.
Before publication, the job reads the staged metadata back and compares it with
the requested repeated values and pictures.

- FLAC keeps STREAMINFO, seek tables, embedded CUE sheets, application blocks,
  padding and unknown blocks. Tag changes keep the comment vendor and untouched
  field values, including names containing `~`, which RFC 9639 allows. Reading
  and writing use the same FLAC comment rules as output validation. Artwork
  changes replace only picture blocks.
- MP3 keeps the ID3v2 version (2.2, 2.3 or 2.4) and the bytes of untouched
  private/unknown frames. The same core ID3 writer and field mapping as MP3
  encoding write the edited frames. The text encoding, repeated-values choice,
  track format, padding and unsynchronisation come from
  **Compression Options → ID3 Tag**. A file without ID3v2 gets that page's
  version. Track and disc numbers each share one frame with their totals
  (`TRCK`, `TPOS`), so editing a total rewrites the number beside it. Editing
  one field replaces its matching frames. The writer shifts chapter byte
  offsets and ASPI seek-index starts by the change in metadata-prefix length,
  including positions inside nested chapter frames. Chapter times,
  unknown-offset sentinels, descriptions and table ordering stay unchanged, as
  the [ID3 chapter specification](https://id3.org/id3v2-chapters-1.0)
  requires. ASPI's indexed length and fractional seek points stay unchanged,
  following [ID3v2.4 section 4.30](https://id3.org/id3v2.4.0-frames). If moving
  the audio would require interpreting a compressed, encrypted or otherwise
  encoded position frame, the job rejects the file before publication. Untouched
  comment language/description and picture details stay as they were.
- The reader accepts native FLAC and ID3v2.2/2.3/2.4 tags, with or without
  tag-level unsynchronisation. The job rejects extended headers and other
  tag-level flags before writing. It keeps existing ID3v1 tails and warns about
  them. On files that contain only ID3v1, the job copies untouched fields into
  the new ID3v2 tag so they stay visible beside the edited values. MP3 text
  cannot hold an empty replacement value. Use **Remove field** to clear a field.
  ID3v2.3 DATE edits accept four-digit years.
- ID3v2.2/2.3 keep repeated values apart with a null or join them with "/", as
  the ID3 Tag page sets. With separate values, older readers may show only the
  first one. With joined values, review notes that the values become one text.
  ID3v2.2/2.3 also hold a date only as a year or a full date, and review says
  so. MP3 pictures need unique descriptions, or one picture replaces another.

The current limits are 1,000 files, 32 MiB of metadata per file, and 128 MiB
each for scanned and prepared metadata prefixes per batch, plus the native
tag/picture bounds. Review counts each prepared prefix, including added artwork,
and stops at the first file that exceeds the batch limit. These limits count
encoded metadata and do not cap the application's total memory usage. The job
streams audio in bounded blocks and rechecks inputs and destinations before
publication. Duplicate destinations, unrelated existing files, redirected paths
and changes to reviewed inputs fail safely. Selected files can be renamed to
each other's names. A batch must stay on one filesystem. A case-only rename
currently needs an intermediate name.

Publication reuses the shared replacement helper. Temporary files and links to
originals exist only while the job applies the changes. Cancellation or an
ordinary publication failure rolls back the batch. A cleanup failure after a
completed publication appears as a separate report, and the update still counts
as successful. If rollback itself fails, the message names the folder that holds
the retained originals. This synchronous workflow does not yet journal restart
recovery across process termination. A force-quit during publication is not a
cancellation.

## Code responsibilities

| Module | Responsibility |
| --- | --- |
| `core/tagging` | Explicit field/artwork changes over the native metadata model |
| `audiofiles/tagging` | Preserve container blocks/frames and prepare metadata prefixes |
| `core/tagging/id3.py` | ID3v2.2/2.3/2.4 and ID3v1 writer and tag splitter shared with encoding |
| `encoding/id3.py` | Native fields to ID3 frames, and the ID3 reader, shared with encoding |
| `audiofiles/id3_fields.py` | Native-field/ID3-frame names |
| `application/tagging/prepare.py` | Read-only scanning, naming, collision checks and frozen plans |
| `application/tagging/cue.py` | Rewrite selected FILE references without regenerating CUE content |
| `application/tagging/job.py` | Stage, verify and publish a checked batch |
| `outputs/replacement.py` | Shared replacement/removal rollback |
| `ui/tagging` | File selection, explicit edits, review and background job controls |

OAC's core ID3 writer writes MP3 tags, and Mutagen reads them. FLAC uses a
shared comment reader/writer. Both keep untouched raw blocks and frames.
Neither runs a whole-document conversion, which could upgrade versions or
discard unknown frames. See the
[Mutagen ID3 guide](https://mutagen.readthedocs.io/en/latest/user/id3.html) and
[FLAC API](https://mutagen.readthedocs.io/en/latest/api/flac.html).

## Offline validation

Extract FLAC and MP3 from **Help → Virtual CD drive**, then open those saved
files in this command. This uses the ordinary tagging code and no network
connection. `tests/tagging/test_demo.py` runs both codecs through ordinary
extraction, offline verification, editing and renaming. Other tests check
repeated values, raw unknown frames/blocks, CUE references, collisions,
cancellation, rollback, cleanup failures, artwork previews and work staying off
the UI thread. Regression cases cover case-variant CUE references, every ID3v2
version with and without unsynchronisation
(`tests/tagging/test_id3_versions.py`), growing/shrinking tags with chapter
offsets, ASPI seek indices, whitespace in field names, multiline repeated
values, the complete FLAC field-name range, relocated artwork links and
aggregate artwork-limit errors. Naming accepts combined track/disc numbers such
as `2/12` and `1/3`. Separate total fields take precedence when present.
