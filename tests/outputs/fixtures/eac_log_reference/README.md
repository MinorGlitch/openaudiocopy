# Extraction-log expectations

These are manually authored expected OpenAudioCopy report bodies. They are not
captured application logs. See `docs/EXTRACTION_LOGS.md` for fields and outcomes.

The fixtures cover ordinary Copy, Test-only, Test & Copy, Image, Range and Index
sections, plus interrupted and failed publication results. They intentionally
retain explicit failure and coverage warnings, use native read-effort measurements,
and report output failures explicitly. Routine successful status and
comparison diagnostics belong to the manifest rather than these report bodies.
OpenAudioCopy remains the writer. These body-layout fixtures explicitly disable
the optional log checksum; separate checksum and integration tests cover its
algorithm, setting, saved files, appended reports and repair outcomes.

PCM is 44,100 stereo frames of `(10000, -5000)`, independently CRC-32 checked as
`BD98EE7C`. AccurateRip values are supplied database-result model facts, not
checksum-algorithm conformance fixtures. Copy measurements are 0.25 seconds
and 150/152 baseline/requested sectors; Test measurements are 0.5 seconds and
150/160. Thus Copy displays 4.0 X / 98.6%, Test displays 2.0 X / 93.7%, and
Test & Copy must select the Copy measurements.
