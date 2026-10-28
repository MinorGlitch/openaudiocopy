"""Translate profile percentages into validated output-processing choices."""

from openaudiocopy.core.models.normalization import NormalizationSettings

from .model import SettingsSnapshot


def normalization_settings(snapshot: SettingsSnapshot) -> NormalizationSettings:
    return NormalizationSettings(
        enabled=bool(snapshot.get("normalization/enabled")),
        target_percent=int(snapshot.get("normalization/target")),
        lower_percent=int(snapshot.get("normalization/lower_threshold")),
        upper_percent=int(snapshot.get("normalization/upper_threshold")),
    )
