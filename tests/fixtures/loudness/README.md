# Loudness references

`ffmpeg.json` records an independent FFmpeg ebur128 run on the deterministic
signals authored in `tests/loudness/test_scanner.py`. It includes the command,
FFmpeg version, PCM hashes and measured results. FFmpeg is only a reference tool;
it is not needed by the application or these tests.

To reproduce a fixture, pass its stereo little-endian PCM to the recorded command
on stdin. The displayed integrated loudness and sample peak have 0.1 dB precision.
Fixtures cover a steady 1 kHz tone, loud/quiet audio separated by silence, and
different frequencies at equal sample peaks. The gate-boundary regression has an
additional independently checked FFmpeg result in `test_algorithm_review.py`.
