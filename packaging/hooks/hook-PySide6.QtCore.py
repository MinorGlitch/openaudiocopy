"""QtCore without Qt's translations.

The programs' interface is English and installs no Qt translator, so Qt never
reads them.
"""

from bundle_parts import qt_module

hiddenimports, binaries, datas = qt_module("PySide6.QtCore", translations=False)
