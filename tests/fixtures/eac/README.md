# Synthetic EAC profile inputs

These contain only zero-filled synthetic state and explicitly authored test values.
They contain no personal settings, credentials, extracted resources or application code.

The complete files contain a codec entry, two synthetic hosts and one excluded
plugin to exercise variable-length layout boundaries.

Expected values include recovery High, numeric encoder parameter 192, literal
encoder arguments and Unicode test paths. The drive fixtures put read offset 37
in the current-format first compact record and 53 in the older-format record.
Drive record/name association requires review despite the synthetic labels.
`SHA256.json` pins the unchanged fixture bytes. No original writer is a runtime
or test dependency, and OpenAudioCopy has no EAC export implementation.
