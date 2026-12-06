# Extraction-log body expectations

These are hand-authored expected report bodies in EAC 1.8's log format, written
from the specification in `docs/extraction/EXTRACTION_LOGS.md`. They are not captured
application logs and not logs written by EAC. Each file starts at the first
item heading ("Track  1", "Track  1, Index  1" or "Range status and errors") and
runs to the end of the report, including the OpenAudioCopy section that normal
mode writes after "End of status report".

The fixtures cover ordinary Copy, Test-only, Test & Copy, Image, Range and Index
reports, a file that could not be written and cancelled range and index reports.
They follow EAC's conventions:

- a test-only item ends with "Copy OK", as EAC writes no "Test OK";
- a file write error is listed in its item, which keeps "Copy OK", and the
  summary says "There were errors";
- an aborted range ends with "Copy aborted", a blank line and "End of status
  report", without summaries;
- the first track's pre-gap includes the two seconds before the program area.

Facts EAC's log has no line for (pass status, unpublished files, the cause of
the cancellation) appear only in the OpenAudioCopy section. These body
fixtures explicitly disable the optional log checksum; separate checksum and
integration tests cover its algorithm, setting, saved files, appended reports
and repair outcomes.

PCM is 44,100 stereo frames of `(10000, -5000)`, independently CRC-32 checked as
`BD98EE7C`. AccurateRip values are supplied database-result model facts, not
checksum-algorithm conformance fixtures. Copy measurements are 0.25 seconds
and 150/152 baseline/requested sectors; Test measurements are 0.5 seconds and
150/160. Thus Copy displays 4.0 X / 98.6%, Test displays 2.0 X / 93.7%, and
Test & Copy must select the Copy measurements.
