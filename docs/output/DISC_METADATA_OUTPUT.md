# Disc identifiers in CUE output

`CueMetadataSettings` carries two independent options in an `ExtractionPlan`:

- `include_text=True` includes accepted album and track titles, performers and
  composers in the CUE, all three for the album and every track even when empty,
  as EAC writes them. Turning it off leaves those fields out of the CUE; native
  metadata and encoder tags keep them. This option never reads CD-Text.
- `read_codes=False` controls whether preparation reads the disc catalog number
  and the selected audio tracks' ISRCs before a job that creates CUE sheets.

The core planners only map supplied metadata. Drive access belongs to
`application.disc_codes.prepare_disc_codes`, which uses the ordinary cancellable
metadata acquisition service and closes the session before audio extraction.

```python
from dataclasses import replace

from openaudiocopy.application.disc_codes import prepare_disc_codes
from openaudiocopy.core.models.output import CueMetadataSettings

plan = replace(
    plan,
    cue_metadata=CueMetadataSettings(include_text=True, read_codes=True),
)
prepared = prepare_disc_codes(plan, drive, cancel)
plan = prepared.plan
```

The caller must use `prepared.plan` for extraction and subsequent output work.
Its names, selected audio spans and checksum coverage are unchanged. Its album
`BARCODE` and track `ISRC` tags contain valid acquired identifiers where values
were missing. Existing values take precedence; conflicts produce warnings.
Unrelated repeated tags remain ordered and separate. CUE serialization writes
valid identifiers as unquoted `CATALOG` and `ISRC` lines, as EAC does, and
others as `REM BARCODE` or `REM ISRC`. EAC's header holds one genre and the
year; see [the CUE format](AUDIO_OUTPUT.md#cue-sheet-format).

`ExtractionPlan.cue_encoding` (`CueEncoding`) selects the sheet's text
encoding, separately from these metadata options.

`prepared.metadata` retains component statuses and observations for machine
reporting. `prepared.notices` contains only acquisition failures, invalid or
unsupported components, and retained-value conflicts. Missing identifiers are
ordinary results. Cancellation and media changes stop preparation and propagate
to the job; preparation never returns a partially prepared plan.

`tests/disc_metadata/test_output*.py` covers these rules with independent fake
device observations and the closed virtual-disc transport, including absent and
unsupported metadata. No physical drive or online lookup is needed.
