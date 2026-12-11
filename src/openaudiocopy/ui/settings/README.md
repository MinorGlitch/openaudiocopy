# Settings

Qt widgets edit typed settings backed by native CFG profiles. OK applies and
persists the staged values; Cancel and Escape discard edits. Pages scroll when
platform fonts require more space.

Database Options (F12) has EAC's Metadata Provider, Proxy and Export pages. A
provider's own options open in a small dialog whose OK stages them in the sheet;
the same dialog opened from the main window's provider menu saves on OK. The
proxy password is saved as plain text in the CFG file; left empty, it is asked
for once per session and kept only in memory. See
[Database Options](../../../../docs/metadata/METADATA.md#database-options).

Settings cover extraction, naming, normalization, output presets, drive reading,
metadata services and playback. Optional features stay visibly unavailable until
their integrations exist. Filename previews use demonstration metadata and do
not write files. A selected encoder executable requires explicit configuration.

OAC Options ends with a Shortcuts page for every menu command of the main
window, WAV editor and CD Layout Editor. OK refuses a key given to two commands
of one window. See [keyboard shortcuts](../../../../docs/ui/KEYBOARD_SHORTCUTS.md).

Beginner mode, on the Tools page, hides advanced pages and options and sets
them as EAC does when it is turned on. See
[Beginner mode](../../../../docs/ui/BEGINNER_MODE.md).

The configuration wizard stages its choices until Finish. Drive capabilities and
sample correction belong to the selected device; virtual workspace settings stay
separate from real-drive settings.

Tests cover persistence, cancellation, binding-key uniqueness, input validation,
control dependencies, previews and wizard completion. See
[disc layout](../../../../docs/extraction/DISC_LAYOUT.md),
[encoding](../../../../docs/output/ENCODING.md), and
[MP3](../../../../docs/output/MP3.md) for the underlying services.
