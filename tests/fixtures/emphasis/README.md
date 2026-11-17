# Independent de-emphasis reference

`source.pcm` is authored stereo 44.1 kHz signed 16-bit little-endian PCM containing
tones and impulses, not music. `sox-deemphasis.pcm` is its independent SoX output
with automatic dithering disabled. `fixture.json` records the exact command and
input/output SHA-256. The installed executable did not return a version string
in the reference capture; no version is inferred.

Tests compare delivered samples within one integer unit, exact chunk invariance,
and an independently calculated analog 50/15 µs magnitude response. SoX is not
needed to run them or the application.
