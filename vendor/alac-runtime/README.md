# ALAC runtime

Builds the upstream `refalac` executable from the Git submodule `upstream/qaac`,
pinned to commit `db75653e610ca41e239b4259ea667bd90e648440` (refalac 3.07).
Run `git submodule update --init --recursive` after cloning; the source package
includes the submodule's files, so wheel builds need no codec download.

Upstream: <https://github.com/nu774/qaac>

Only `refalac` is built and installed. It uses Apple's open ALAC implementation
and the upstream M4A reader/writer, without iTunes or the proprietary Windows
CoreAudio runtime. Optional codecs are not bundled; OpenAudioCopy supplies PCM
for encoding and uses this executable only to decode ALAC.

The executable supports Windows, Linux and macOS through upstream's CMake
build. Platform validation belongs in the ordinary installer matrix.
Upstream's ALSA playback backend is disabled: playback belongs to OpenAudioCopy.

See LICENSES.md and the installed licenses for the component notices.
