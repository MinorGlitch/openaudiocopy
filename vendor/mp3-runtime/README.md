# MP3 runtime

Builds LAME 4.0 and a small streaming mpg123 1.33.7 decoder executable from pinned
local source archives. No runtime downloads or system audio libraries are needed.
The LAME CMake target uses the upstream library/frontend source lists with native
type/header checks. Decoder support is disabled in LAME; validation uses mpg123.
The decoder uses mpg123's upstream CMake library build. Both are statically linked
with license texts included in the wheel; source archives and build definitions
are included in the source distribution.

Sources:
- https://downloads.sourceforge.net/project/lame/lame/4.0/lame-4.0.tar.gz
- https://www.mpg123.de/download/mpg123-1.33.7.tar.bz2

The CMake file pins SHA-256 hashes. The helper only selects signed stereo 16-bit
44.1 kHz output, seeks in gapless sample positions and writes bounded little-endian
PCM to stdout. It owns no playback device. Windows uses wide-character paths and
binary output. The application validates complete MPEG structure separately.

The `arm64-fpu.cmake` build patch changes upstream's FPU detection to treat all
AArch64 targets as having floating-point support. The architecture mandates it;
CMake's host `HAS_FPU` query incorrectly returns false in Linux arm64 containers.
The patch checks the exact source line and changes no decoder algorithms.
