"""QtNetwork without Qt's TLS backends.

QtMultimedia links QtNetwork, but the programs make no Qt network requests;
their HTTPS goes through Python's ssl module.
"""

from bundle_parts import qt_module

hiddenimports, binaries, datas = qt_module(
    "PySide6.QtNetwork",
    unused_plugins=("tls",),
)
