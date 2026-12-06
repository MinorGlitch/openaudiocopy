# Metadata and library UI baseline

This pass uses EAC 1.8's dialogs as the reference. The original arrangement is
the reference where a corresponding EAC screen exists. It does not justify
removing native format support, repeated tags, import conflict review, or the
user's agreed provider workflow.

| Screen | Original reference | Current arrangement |
| --- | --- | --- |
| Browse Database | EAC's local database browser | Expandable CD/track tree. Primary Extended, Clipboard, Apply CD, Delete CD and OK commands restored. Selecting a track opens its track row in Extended. Search, filters and pagination remain; native backup, restore, export and batch-query commands are in Library tools. |
| Extended CD information | EAC's extended information dialog, reached by the browser's Extended command | Album and track editing remain separate tabs. Removed the permanent explanatory paragraph. Native artwork and checksum history remain separate tabs. |
| Edit extended track information | EAC's track chooser with Extended and OK | Same list, buttons and default button. The highlighted track is preselected, the window stays open between edits, and tracks with extended information are bold. |
| Clear actual CD information | EAC's confirmation with a base name | Same warning and Base name field. The base name is remembered; disc-read facts (UPC, ISRCs, CRCs, gaps, first track number) are kept, and cover art and provider links are removed. |
| Get CD Information | EAC's match selection dialogs | Multiple matches open on Select CD with edition columns and a track preview. CD information review and artwork occupy separate pages. A single fully loaded match opens its field review. |
| Edit Tags and Filenames | EAC's tag editing dialog | Restored direct Title, Artist, Album, Comment, Date, Genre and Track number fields. All fields and Filenames are secondary pages. A list-valued or multiline tag uses the individual-values editor instead of flattening data into the common form. This saved-file tool opens independently of the main window and disc playback. |
| Batch metadata queries | Original batch queries are the behavioral antecedent, not a verified match for OAC's persistent queue | Kept the native saved-query queue. Pagination belongs with the list; retry/remove and run/stop/review are separate action groups. Results reuse the same chooser. |
| Import EAC Database | No corresponding native EAC-to-OAC migration screen | Kept explicit merge decisions and conflict validation. Selected-disc details and import notes share a tabbed area instead of occupying three permanent content panels. |
| Import Profile | EAC's profile dialog creates profiles; it is not an import review | Settings, Output presets, Drives and grouped Notes tabs. Do not reproduce profile-creation subset controls as if they were import semantics. |
| Export CD information | Original database export commands | Existing Save As and bounded asynchronous save progress retained. DB Text File and Export Whole Database To → DB Text File added in EAC's places; CSV kept as OAC's addition. |
| Database Options | EAC's freedb / Database Options sheet, its metadata plugins' options windows and its proxy password prompt | EAC's three pages, labels and token list; proxy page captioned Proxy. Provider settings moved into per-provider dialogs opened by EAC's button; Work offline retained under the provider row. |
| CD-Text file import/export | Original CD-Text file commands; OAC supports additional language blocks | Existing language/encoding selection and metadata review retained. Import uses the ordinary chooser. The compact export form remains appropriate. |
| Artwork editor | No verified original equivalent for OAC's collection editor | Role, description, repeated pictures and asynchronous preview retained. |

## Preserved choices

Provider selection remains on the main toolbar and opening lookup starts the
search. There is no repeated provider selector or Search button in the review
window. Applying metadata saves the accepted native record automatically. Each
candidate keeps its own draft while switching between results.

The tag form edits drafts only. Review and Apply still validate the whole batch
and preserve compressed audio. EAC's ID3v1-only behavior and fixed record limits
are not reproduced. Clipboard output follows
EAC's artist/album heading and numbered track/duration layout; missing native
durations remain blank rather than becoming invented zero lengths.

## Checks

Qt tests exercise tree expansion, disc clipboard text, track-specific Extended
selection, multiple-result selection and draft preservation, common-field edits
with repeated native tags, nonmodal entry and shutdown while artwork/publication
workers are active. Deferred library application is cancelled on shutdown,
window deletion or a changed insertion. Common-form edits refresh the matching
individual-values field without clearing unrelated pending field edits. Library,
metadata, tagging and import tests use the closed
virtual transport or deterministic file fixtures. Offscreen Qt screenshots of
the library, metadata chooser and tag form were inspected at their default
sizes. These checks do not claim a pixel comparison with a running EAC instance.
