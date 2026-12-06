# Included license texts

- `GPL-3.0-only.txt` is an exact copy of the project's root `LICENSE`.
- `qt/` contains unmodified license texts from Qt for Python 6.12.0, used when
  an installed Qt wheel names a license but does not include its text:
  - https://code.qt.io/cgit/pyside/pyside-setup.git/plain/LICENSES/LGPL-3.0-only.txt?h=6.12.0
  - https://code.qt.io/cgit/pyside/pyside-setup.git/plain/LICENSES/GPL-2.0-only.txt?h=6.12.0
  - https://code.qt.io/cgit/pyside/pyside-setup.git/plain/LICENSES/GPL-3.0-only.txt?h=6.12.0
- `SQLite.txt` is SQLite's unmodified public-domain notice, downloaded from
  https://raw.githubusercontent.com/sqlite/sqlite/master/LICENSE.md on 2026-10-28.
- `SoX.txt` identifies the SoX spectrogram palette and includes the unmodified
  LGPL 2.1 text from the installed SoX 14.4.2 distribution. Source attribution and
  the pinned reference are also in `docs/editor/SPECTROGRAM.md`.

The other notices are read from installed packages. Python's notice comes from
its standard-library directory. pybind11's notice is included in the audio-core
package, copied unchanged from the pybind11 3.1.0 wheel used for the build.
That package also includes KISS FFT's BSD-3-Clause and libebur128's MIT
copyright and license texts.

These files support offline reading. Retain the notices included by each package
when distributing the application; this directory is not a complete inventory
of licenses for all libraries included by Qt or the operating system.
