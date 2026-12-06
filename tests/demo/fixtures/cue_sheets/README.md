# Reference CUE sheets of the short virtual test disc

One sheet for each of EAC 1.8's CUE writers, planned for the short test disc
(`quick`, Clean disc) with fixed metadata: two genres, a date, a catalog number,
an ISRC, a track performer, a track composer, quotes and a title longer than 80
bytes. `tests/demo/test_cue_sheets.py` defines them:

| Sheet | Writer | Arrangement |
| --- | --- | --- |
| `noncompliant.cue` | Noncompliant | Track files, gaps appended to the previous track |
| `leftout.cue` | Gaps left out | Track files, gaps left out |
| `corrected.cue` | Corrected | Track files, gaps appended to the next track |
| `single.cue` | Single file | Image |

EAC log compatibility mode is on, so `REM COMMENT` does not change with
OpenAudioCopy's version. The sheets are frozen: a change to them is a change to
the CUE format or to the virtual disc, and must be reviewed as such. They are
not sheets written by EAC. See docs/output/AUDIO_OUTPUT.md.
