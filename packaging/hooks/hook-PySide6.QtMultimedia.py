"""QtMultimedia without its media backends and translations.

The backends, Qt's FFmpeg among them, play and record media files. The
programs use only the device list and raw PCM input and output, which
QtMultimedia provides without a backend.
"""

from bundle_parts import qt_module

hiddenimports, binaries, datas = qt_module(
    "PySide6.QtMultimedia",
    unused_plugins=("multimedia", "video/gstvideorenderer", "video/videonode"),
    translations=False,
)
