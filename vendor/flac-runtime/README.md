# Bundled reference FLAC tools

Builds unmodified FLAC 1.5.0 `flac` and `metaflac` executables from the Git
submodule `upstream/flac`, at upstream's 1.5.0 release tag
(https://github.com/xiph/flac/releases/tag/1.5.0). Every file the tag shares
with the official release archive is identical; the archive adds only autotools
and generated documentation files, which this CMake build does not use.

Run `git submodule update --init --recursive` after cloning. The source package
includes the submodule's files for offline builds and source distribution.
libFLAC and the MSVC runtime are linked statically. Ogg support, examples and tests
are disabled. Windows tools do not depend on a separately installed Visual C++
runtime redistributable.
Each platform builds its own executable wheel; no Python ABI binding is used.
Upstream copyright and license files ship beside the executables. The command
line tools are GPL-2.0-or-later and libFLAC is BSD-3-Clause. The complete unmodified
corresponding source and this build recipe are in the runtime source package.

Build with `uv build --all-packages` from the workspace. Supported release builds
must run the application's codec and package checks on the target platform.
