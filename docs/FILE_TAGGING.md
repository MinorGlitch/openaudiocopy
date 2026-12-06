# Batch tag editing and renaming

Open **Tools → Edit Tags and Filenames…** and select FLAC, MP3, ALAC or Opus files. No disc
needs to be inserted. Scanning, artwork decoding, preparing changes and writing
files run in background workers. Cancel waits for those workers to stop.

Select one or more rows, choose a field, and choose **Replace values** or
**Remove field**. Each separate value has its own entry in the value list.
Select an entry to edit its text, including embedded line breaks. **Add value**
and **Remove value** change the list without interpreting newlines as separators.
**Set field for selected files** records that change in the pending batch. **Keep existing values** removes a pending change to that field.
Selecting files with different values never replaces them automatically.
Unknown text fields appear in the field list and a new name can be entered.
Leading and trailing spaces remain part of a field name, so `ALBUM` and
`ALBUM ` can be viewed, replaced or removed independently.

**Edit selected files' artwork…** starts with the first selected file's pictures.
It shows every picture, its type and description. **Use artwork** explicitly
replaces the artwork list in all selected files; Cancel leaves it untouched.
Removing every picture is an explicit artwork removal. Untouched pictures keep
their original bytes and container details, including pictures the preview cannot
display. New images use the same bounded image reader as other output workflows.
The combined image-data limit is checked before adding an image and before
accepting the list. Validation errors leave the dialog open for correction;
cancelling restores the parent controls without applying any changes.

Enable **Rename files using tags** to use the existing folder and filename
templates. The proposed names use the pending metadata changes. An empty root
keeps each file in its current directory, with any requested album folders below
it. Repeated values are joined only for display and naming, never written back as
a joined tag. Review shows complete destination paths and per-file changes.

Choose **Include CUE sheets…** when renaming audio referenced by a CUE. Only
explicitly selected sheets are updated. Their FILE references change; encoding,
line endings, comments, metadata and indices stay intact. Review honors Unicode
byte-order marks; otherwise it checks UTF-8, Windows-1251 and Windows-1252 against
the referenced files. Every FILE reference must resolve. Missing references or
ambiguous encodings stop review
before any rename; correct the references or save the CUE as UTF-8 with a BOM and
review again. References are matched
by filesystem identity, so alternate case or Unicode spelling on a filesystem
that accepts it still follows a renamed file. Distinct files on case-sensitive
volumes remain distinct. Moving a FLAC into another folder also adjusts relative
linked-artwork URIs to retain their original targets. Review reports those
adjustments. Pictures are not fetched, moved or copied; absolute URIs remain
unchanged. Other sidecars, playlists, extraction logs and database records are
not rewritten.

**Review changes** checks the batch and displays warnings. Changing an edit or
naming setting invalidates that review. **Apply reviewed changes** stages and
checks every changed file before publishing the batch. Results distinguish
updated and unchanged files, cancellation, failure and cleanup warnings.

## Preservation and file safety

This command never encodes or decodes the compressed audio. FLAC and MP3 metadata changes copy the audio tail unchanged and verify it with
SHA-256. M4A and Ogg edits may move or repaginate audio; they compare the compressed
packets before and after editing. Opus also preserves its header gain and timing.
The staged metadata is read back and compared with the requested repeated values
and pictures before publication.

- FLAC retains STREAMINFO, seek tables, embedded CUE sheets, application blocks,
  padding and unknown blocks. Tag changes retain the comment vendor and untouched
  field values, including names containing `~` allowed by RFC 9639. Reading and
  writing use the same FLAC comment rules as output validation. Artwork changes
  replace only picture blocks.
- MP3 retains the ID3v2 version (2.2, 2.3 or 2.4) and untouched
  private/unknown frame bytes. Edited frames are written by the same core ID3
  writer and field mapping as MP3 encoding, with the text encoding,
  repeated-values choice, track format, padding and unsynchronisation set on
  **Compression Options → ID3 Tag**; a file without ID3v2 gets the page's
  version. Track and disc number share one frame (`TRCK`, `TPOS`), so editing
  the total rewrites the number beside it.
  Editing one field replaces its matching frames. Chapter byte offsets and ASPI
  seek-index starts are adjusted by the change in metadata-prefix length,
  including positions inside nested chapter frames.
  Chapter times, unknown-offset sentinels, descriptions and table ordering stay
  unchanged. This follows the [ID3 chapter specification](https://id3.org/id3v2-chapters-1.0).
  ASPI's indexed length and fractional seek points remain unchanged, following
  [ID3v2.4 section 4.30](https://id3.org/id3v2.4.0-frames).
  Compressed/encrypted or otherwise encoded position frames are rejected before
  publication if moving the audio would require interpreting them. Untouched
  comment language/description and picture details are retained.
- The reader accepts native FLAC and ID3v2.2/2.3/2.4 tags, with or without
  tag-level unsynchronisation. Extended headers and other tag-level flags are
  rejected before writing. Existing ID3v1 tails are preserved with a warning.
  On files containing only ID3v1, untouched fields are copied into the new ID3v2
  tag so they remain visible alongside the edited values. MP3 text cannot contain
  an empty replacement value: use
  **Remove field** instead. ID3v2.3 DATE edits accept four-digit years.
- Repeated ID3v2.2/2.3 values are kept apart by a null or joined with "/", as
  the ID3 Tag page says. Kept apart, older readers may show only the first
  value; joined, review notes that the values become one text. ID3v2.2/2.3 also
  hold a date only as a year or a full date, and review says so. MP3 pictures
  need unique descriptions so separate pictures do not replace each other.

The current limits are 1,000 files, 32 MiB of metadata per file, and 128 MiB
each for scanned and prepared metadata prefixes per batch, plus the native
tag/picture bounds. Review counts each prepared prefix, including added artwork,
and stops at the first file that exceeds the batch limit. These are encoded
metadata limits, not a limit on the application's total memory usage. Audio is
streamed in bounded blocks. Inputs and destinations are rechecked before publication.
Duplicate destinations, unrelated existing files, redirected paths and changes
to reviewed inputs fail safely. Renaming selected files to each other's names is
supported. A batch must stay on one filesystem; case-only renames currently
require an intermediate name.

Publication reuses the shared replacement helper. Temporary files and links to
originals exist only while applying the changes. Cancellation or an ordinary
publication failure rolls back the batch. Cleanup failure after a completed
publication is reported separately and does not turn it into a failed update.
If rollback itself fails, the message identifies the folder containing retained
originals. This synchronous workflow does not yet journal restart recovery across
process termination; do not treat a force-quit during publication as cancellation.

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

MP3 tags are written by OAC's core ID3 writer and read with Mutagen; FLAC uses
a shared comment reader/writer. Both retain untouched raw blocks and frames. It does not use
a whole-document conversion that could upgrade versions or discard unknown
frames. See the
[Mutagen ID3 guide](https://mutagen.readthedocs.io/en/latest/user/id3.html) and
[FLAC API](https://mutagen.readthedocs.io/en/latest/api/flac.html).

## Offline validation

Extract FLAC and MP3 from **Help → Virtual CD drive**, then open those saved files
in this command. No network or special tagging algorithm is involved.
`tests/tagging/test_demo.py` exercises both codecs through ordinary extraction,
offline verification, editing and renaming. Other tests check repeated values,
raw unknown frames/blocks, CUE references, collisions, cancellation, rollback,
cleanup failures, artwork previews and work staying off the UI thread. Regression
cases cover case-variant CUE references, every ID3v2 version with and without
unsynchronisation (`tests/tagging/test_id3_versions.py`), growing/shrinking tags with
chapter offsets, ASPI seek indices, whitespace in field names, multiline repeated
values, the complete FLAC field-name range, relocated artwork links and aggregate
artwork-limit errors. Naming accepts combined track/disc numbers such as `2/12`
and `1/3`; separate total fields take precedence when present.
