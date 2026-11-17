# Opus runtime

Builds the upstream `opusenc` and `opusdec` command-line tools from pinned local
source archives. The CMake wrapper uses the source lists from their upstream
Makefile.am files, so the same executables can be packaged on Windows, Linux
and macOS without a system codec installation.

| Component | Version | Upstream |
| --- | --- | --- |
| opus-tools | 0.2 | https://opus-codec.org/downloads/ |
| libopus | 1.6.1 | https://opus-codec.org/downloads/ |
| libopusenc | 0.3 | https://opus-codec.org/downloads/ |
| opusfile | 0.12 | https://opus-codec.org/downloads/ |
| libogg | 1.3.6 | https://xiph.org/ogg/ |

SHA-256 checks are in CMakeLists.txt. Licenses are installed with the tools.
The encoder receives PCM through OpenAudioCopy's existing output pipeline.
The decoder uses local files, with no HTTP, TLS, FLAC-input or native playback
dependency. The upstream resampler handles conversion between CD audio and
Opus's 48 kHz timeline.
