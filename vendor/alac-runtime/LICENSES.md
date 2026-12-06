# refalac component licenses

This package distributes a separate, unmodified upstream `refalac` executable.
Its source is the qaac Git submodule at `upstream/qaac`.

- qaac/refalac application code: public domain, with the exceptions in COPYING.QAAC.
- Apple ALAC: Apache License 2.0.
- TagLib: LGPL 2.1 or MPL 1.1; both notices are supplied.
- uchardet: MPL 1.1 / GPL 2.0 / LGPL 2.1.
- libogg: BSD-style license.
- libsoundio: MIT.
- utfcpp: Boost Software License 1.0.
- Ooura FFT: permissive notice in COPYING.FFT.
- Fraunhofer mmtisobmff and ilo: Fraunhofer FDK MPEG-H Software License.
- Bundled declarations and Windows getopt: their original header notices.

The complete applicable notices are installed beside the executable. The
application does not link these libraries into its Python or native modules.
