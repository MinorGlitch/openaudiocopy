"""Shared read-feature progress text for the setup and drive-options windows."""

from openaudiocopy.devices.hardware.detection.model import DetectionProgress


def progress_text(update: DetectionProgress) -> str:
    minutes, seconds = divmod(int(update.elapsed_seconds), 60)
    return f"{update.phase} · {minutes}:{seconds:02d} · {update.reads:,} reads"
