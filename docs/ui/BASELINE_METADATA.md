# Metadata and library UI baseline

This pass uses EAC 1.8's dialogs as the reference. Where a corresponding EAC
screen exists, its original arrangement is the reference. Following that
arrangement never removes native format support, repeated tags, import conflict
review, or the provider workflow the user agreed to.

| Screen | Original reference | Current arrangement |
| --- | --- | --- |
| Browse Database | EAC's local database browser | Expandable CD/track tree. Primary Extended, Clipboard, Apply CD, Delete CD and OK commands restored. Selecting a track opens its track row in Extended. Search, filters and pagination remain. Native backup, restore, export and batch-query commands are in Library tools. |
| Extended CD information | EAC's extended information dialog, reached by the browser's Extended command | Album and track editing remain separate tabs. Removed the permanent explanatory paragraph. Native artwork and checksum history remain separate tabs. |
| Edit extended track information | EAC's track chooser with Extended and OK | Same list, buttons and default button. The highlighted track is preselected, the window stays open between edits, and tracks with extended information are bold. |
| Clear actual CD information | EAC's confirmation with a base name | Same warning and Base name field. OAC remembers the base name. It keeps disc-read facts (UPC, ISRCs, CRCs, gaps, first track number) and removes cover art and provider links. |
| Get CD Information | EAC's match selection dialogs | Multiple matches open on Select CD with edition columns and a track preview. CD information review and artwork occupy separate pages. A single fully loaded match opens its field review. |
| Edit Tags and Filenames | EAC's tag editing dialog | Restored direct Title, Artist, Album, Comment, Date, Genre and Track number fields. All fields and Filenames are secondary pages. A list-valued or multiline tag uses the individual-values editor, so the common form never flattens its data. This saved-file tool opens independently of the main window and disc playback. |
| Batch metadata queries | Original batch queries are the behavioral antecedent. They are not a verified match for OAC's persistent queue | Kept the native saved-query queue. Pagination belongs with the list. Retry/remove and run/stop/review are separate action groups. Results reuse the same chooser. |
| Import EAC Database | No corresponding native EAC-to-OAC migration screen | Kept explicit merge decisions and conflict validation. Selected-disc details and import notes share one tabbed area and no longer occupy three permanent content panels. |
| Import Profile | EAC's profile dialog creates profiles and has no import review | Settings, Output presets, Drives and grouped Notes tabs. Do not reproduce profile-creation subset controls as if they were import semantics. |
| Export CD information | Original database export commands | Existing Save As and bounded asynchronous save progress retained. DB Text File and Export Whole Database To → DB Text File added in EAC's places. CSV kept as OAC's addition. |
| Database Options | EAC's freedb / Database Options sheet, its metadata plugins' options windows and its proxy password prompt | EAC's three pages, labels and token list, with the proxy page captioned Proxy. Provider settings moved into per-provider dialogs opened by EAC's button. Work offline retained under the provider row. |
| CD-Text file import/export | Original CD-Text file commands. OAC supports additional language blocks | Existing language/encoding selection and metadata review retained. Import uses the ordinary chooser. The compact export form remains appropriate. |
| Artwork editor | No verified original equivalent for OAC's collection editor | Role, description, repeated pictures and asynchronous preview retained. |

## Preserved choices

Provider selection stays on the main toolbar, and opening lookup starts the
search. The review window has no second provider selector or Search button.
Applying metadata saves the accepted native record automatically. Each
candidate keeps its own draft while the user switches between results.

The tag form edits drafts only. Review and Apply still validate the whole batch
and keep the compressed audio unchanged. OAC does not reproduce EAC's
ID3v1-only behavior or its fixed record limits. Clipboard output follows EAC's
artist/album heading and numbered track/duration layout. A missing native
duration stays blank, and OAC does not invent a zero length for it.

## Checks

Qt tests run tree expansion, disc clipboard text, track-specific Extended
selection, multiple-result selection and draft preservation, common-field edits
with repeated native tags, nonmodal entry and shutdown while artwork/publication
workers are active. Shutdown, window deletion or a changed insertion cancels
deferred library application. Common-form edits refresh the matching
individual-values field and keep unrelated pending field edits. Library,
metadata, tagging and import tests use the closed virtual transport or
deterministic file fixtures. Offscreen Qt screenshots of the library, metadata
chooser and tag form were inspected at their default sizes. These checks do not
claim a pixel comparison with a running EAC instance.
