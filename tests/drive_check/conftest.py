"""Import Drive Check from its workspace folder when it is not installed.

Drive Check is a separate workspace member that `uv sync` installs only with
`--all-packages`, so the suite finds it beside the repository instead.
"""

import importlib.util
import sys
from pathlib import Path

if importlib.util.find_spec("openaudiocopy_drive_check") is None:
    source = Path(__file__).resolve().parents[2] / "tools" / "drive-check" / "src"
    sys.path.insert(0, str(source))
