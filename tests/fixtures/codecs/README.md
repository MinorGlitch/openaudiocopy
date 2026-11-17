# Independent container fixtures

Generated on macOS, 2026-10-29 from authored stereo PCM, not personal recordings.
The 44,147-frame input matches `tests/audio_codecs/helpers.py:pcm`.

- `apple.m4a`: `/usr/bin/afconvert -f m4af -d alac input.wav apple.m4a`.
  Apple's Audio File Convert 2.0, system encoder.
- `ffmpeg.m4a`: `ffmpeg -v error -i input.wav -c:a alac ffmpeg.m4a`.
  FFmpeg 9.0.2, native ALAC encoder; includes a neutral edit-list entry.
- `ffmpeg.opus`: `ffmpeg -v error -i input.wav -t 1 -c:a libopus ffmpeg.opus`.
  Same FFmpeg executable, independent muxing path, exactly one second.

The test suite reads these frozen files. FFmpeg and Apple's converter are not
runtime dependencies and are not needed to run these tests.
