"""EAC's beginner mode: what turning it on changes.

Beginner mode hides advanced commands, pages and options. Turning it on sets
the options it hides to the values a beginner needs, as EAC does. Turning it
off shows them again without restoring what they were.
"""

from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType

from openaudiocopy.core.models.encoding import OutputPreset

from .fields import SettingValue

BEGINNER_MODE = "tools/beginner_mode"

# Options its pages no longer show.
BEGINNER_VALUES: Mapping[str, SettingValue] = MappingProxyType(
    {
        "extraction/sync_track_junctions": True,
        "extraction/fill_missing_samples": True,
        "general/display_frames": True,
    }
)

# A drive's offset choices on Offset / Speed. They are left alone for a drive
# whose read offset came from AccurateRip. The read offset itself is kept.
BEGINNER_DRIVE_VALUES: Mapping[str, SettingValue] = MappingProxyType(
    {
        "drive/offset/mode": "read",
        "drive/offset/combined_samples": 0,
        "drive/offset/overread": False,
    }
)


def turned_on(before: bool, values: Mapping[str, SettingValue]) -> bool:
    """Whether a set of changes turns beginner mode on."""
    return not before and bool(values.get(BEGINNER_MODE, False))


def beginner_outputs(presets: tuple[OutputPreset, ...]) -> tuple[OutputPreset, ...]:
    """The output presets with only the first enabled one still in use.

    EAC's beginner mode turns its additional external compression off; the
    presets after the first stand for it here. They are kept, unticked.
    """
    first = next((preset for preset in presets if preset.enabled), None)
    return tuple(
        preset if preset is first else replace(preset, enabled=False)
        for preset in presets
    )
