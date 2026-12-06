# CTDB log reporting

`outputs/report_ctdb.py` writes the copy pass's CUETools DB result the way the
EAC plugin writes it. The plugin is CUETools DB Plugin V2.2.6, and its
`AudioDataTransfer.EndOfSession` and `CUEToolsDB.GenerateLog` methods write the
section. OAC uses EAC's external-section framing after `End of status report`:

```
---- CUETools DB Plugin V2.2.6

[CTDB TOCID: <TOC identifier>] found
Track | CTDB Status
  1   | (12/12) Accurately ripped
  2   | (12/12) Differs in 23517 samples @00:01:05-00:01:24
```

- The heading names the plugin only in EAC log compatibility mode. Normal logs
  use `---- CUETools DB verification`, because OpenAudioCopy is not the plugin.
- The status is `found`, `disk not present in database`, or `database access
  error: <detail>`. The privacy setting applies to any path in the detail.
- The table appears only for a found disc with positive total confidence. Rows
  use audio-track ordinals, `" {n,2}   | "`, and the plugin's status texts:
  `(confidence/total) Accurately ripped`, `differs in N samples @positions`
  alternatives joined by `, or `, or `No match`. The first confidence is padded
  to the width of the total. The writer first coarsens a status longer than
  1,024 characters, then cuts it with `...`.
- `If you are sure that your rip contains errors, you can use CUETools to
  repair it.` follows when the best recoverable record outweighs the matching
  ones.
- OpenAudioCopy does not submit results, so there is no `Submit result:` line.

The plugin writes nothing when the copy did not read the whole disc in
sequence. A selection of tracks, a range, a skipped or failed track, a
test-only run or an interrupted copy therefore gets no CTDB section. Catalog
excerpts get none either.

## In the OpenAudioCopy section

OAC writes these results under `CUETools DB test pass` or `CUETools DB copy
pass`:

- the test pass's result;
- an incomplete copy pass, with its reason;
- a found disc with no positive-confidence record;
- limits of the difference analysis: the automatic limit reached, recovery data
  unavailable, or differences that could not be localized.

The manifest keeps every pass's full result.

## Confidence and track coverage

The denominator is total database-entry confidence. Each matching entry
contributes its confidence once per track. A verified program supports all
covered tracks. Without one, each track needs its own complete coverage, matching
CRC and positive confidence. Missing data and zero-confidence records cannot
establish verification. Results keep the entry identity, confidence,
comparison offset and verification method in the manifest. Signature alignment
searches within ±5,879 stereo frames, and the track-CRC fallback within ±2,939.

## Difference localization

Read-only analysis can locate differences from recovery data. It neither
rereads PCM nor changes audio. Difference counts are in 16-bit channel samples,
and the log shows positions as track-relative CD-sector times. Localization
processes at most 16 records and 32 MiB of declared recovery data. The report
names anything it did not process. The virtual workspace supplies frozen
recovery data through its ordinary closed transport. See [CTDB verification](CTDB.md) and [repair](CTDB_REPAIR.md).
