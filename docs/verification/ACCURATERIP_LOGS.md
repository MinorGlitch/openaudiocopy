# AccurateRip extraction-log results

`outputs/report_accuraterip.py` writes AccurateRip results in EAC 1.8's line
forms and summary. The calculations, coverage decision and database matching
stay in the verification core. Copy and Test & Copy report the Copy pass, and
test-only runs report the Test pass. When the Copy pass is missing or
interrupted, the log never reports the Test result in its place.

## One line per track

In a track report, each completed track has exactly one line when
AccurateRip is active:

| Result | Line |
| --- | --- |
| Checksum window not fully read | `     Track not fully ripped for AccurateRip lookup` |
| No record, or a matching record with zero confirmations | `     Track not present in AccurateRip database` |
| Confirmed match | `     Accurately ripped (confidence N)  [OWN]  (AR vV)` |
| Confirmed records, none matching | `     Cannot be verified as accurate (confidence N)  [OWN], AccurateRip returned [DB]  (AR vV)` |

A match shows one version. That is version 2, or version 1 when version 1's
confidence is strictly higher. A mismatch quotes the first database record, in database
order, with its confidence, beside the track's own version 2 checksum.
Confidence is the highest count among the matching records. The writer never
adds counts together.

Range and index reports list the same results per track after
`AccurateRip summary`: `Track NN  ` followed by `not ripped completely`,
`not present in database`, `accurately ripped (confidence N)  [X]  (AR
vV)` or `cannot be verified as accurate (confidence N)  [OWN],
AccurateRip returned [DB]  (AR vV)`. An aborted track is not ripped
completely.

## Summary

EAC counts five categories: accurately ripped, could not be verified, not
present, not fully ripped and canceled. An aborted track counts as canceled.
The summary depends on C, the number of categories that occur:

- Accurate tracks only: `All tracks accurately ripped`.
- Not-present tracks only: `None of the tracks are present in the AccurateRip
  database`.
- A mismatch and no accurate track: when C > 1 the count lines and a blank
  line, then `No tracks could be verified as accurate`, then `You may
  have a different pressing from the one(s) in the database` when the
  report has no error and no track is canceled or not fully ripped.
- Otherwise, with one category, `No tracks could be verified as accurate`. With
  several, the count lines, a blank line and `Some tracks could not be verified
  as accurate` when a track is accurate, otherwise `No tracks could be
  verified as accurate`.

Count lines are a two-character number, a space and `track(s) accurately
ripped`, `track(s) could not be verified as accurate`, `track(s) not present in
the AccurateRip database`, `track(s) not fully ripped for AccurateRip lookup`
or `track(s) canceled`, in that order.

An AccurateRip mismatch never produces `There were errors`.

## In the OpenAudioCopy section

- Every calculated checksum and up to eight database records of a mismatch.
  When there are more records, a count points to the manifest.
- Zero-confidence matches and lookups that gave no result (`AccurateRip:
  Unavailable: …`). A track whose lookup failed has no EAC line, because "not
  present in the database" would not be true.
- [Matches at another pressing's offset](ACCURATERIP_PRESSINGS.md):
  `Matches another pressing (confidence N)  [checksum]  (AR v1, offset +N
  samples)`. Such a track is still a mismatch in EAC's terms.
- Counts outside EAC's categories: tracks matching another pressing at a
  shifted offset and tracks with unavailable results.

`tests/outputs/test_accuraterip_logs.py` covers the line forms, version choice,
first-record mismatches, the summary cases and the native notes.
`tests/demo/test_eac_log_scenarios.py` covers absent, unavailable,
unconfirmed and mismatching AccurateRip answers in the virtual workspace.
