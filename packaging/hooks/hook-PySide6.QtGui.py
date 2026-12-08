"""QtGui without the on-screen keyboard and the GTK theme.

The on-screen keyboard is written in Qt Quick, so it would bring Qt Quick and
QML. The GTK theme would bring the build machine's GTK libraries; without it
Qt draws its own style and uses the desktop portal on Linux.
"""

from bundle_parts import qt_module

hiddenimports, binaries, datas = qt_module(
    "PySide6.QtGui",
    unused_plugins=(
        "platforminputcontexts/qtvirtualkeyboardplugin",
        "platformthemes/qgtk3",
    ),
)
