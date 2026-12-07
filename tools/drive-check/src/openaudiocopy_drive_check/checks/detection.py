"""Detection: Detect Read Features, as Drive Options runs it.

Detection probes the selectable read speeds and returns the drive to its
automatic speed afterwards, so it asks before it runs. Its results configure
Drive Check's loaded drive for the tests after it; nothing is saved.
"""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware.detection.model import (
    DetectionProgress,
    DriveDetection,
    DriveRecord,
    Finding,
)
from openaudiocopy.devices.hardware.detection.report import detection_summary
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import configure

from ..context import CheckContext
from ..model import DriveTest, Group, Outcome, Safety, Status
from .common import kbps_label


def finding_facts(finding: Finding | None) -> dict[str, object] | None:
    if finding is None:
        return None
    return {
        "outcome": finding.outcome.value,
        "reason": finding.reason,
        "observations": finding.observations,
    }


def detection_facts(result: DriveDetection) -> dict[str, object]:
    speeds = result.selectable_speeds
    rule = result.cache.rule
    return {
        "summary": detection_summary(result),
        "cache": finding_facts(result.cache.caching),
        "cache_rule": repr(rule) if rule is not None else None,
        "accurate_stream": finding_facts(result.accurate_stream),
        "c2_support": finding_facts(result.c2_support),
        "overread": finding_facts(result.overread),
        "selectable_speeds": list(speeds.rates) if speeds is not None else None,
        "speed_detail": speeds.detail if speeds is not None else "",
        "lead_out_method": (
            result.lead_out_method.value if result.lead_out_method else None
        ),
    }


def run_detection(
    context: CheckContext, cancel: CancellationToken, *, vendor: bool
) -> Outcome:
    drive = context.require_drive(cancel)
    phases: list[str] = []

    def progress(update: DetectionProgress) -> None:
        if not phases or phases[-1] != update.phase:
            phases.append(update.phase)
            context.log(f"Detection: {update.phase}")

    result = detect(drive, cancel, progress=progress, vendor=vendor)
    if drive.identity is not None:
        context.use_drive(configure(drive, DriveRecord(result)))
    context.detection = result

    facts = detection_facts(result)
    summary = detection_summary(result)
    speeds = result.selectable_speeds
    rates = "unknown"
    if speeds is not None and speeds.rates:
        rates = ", ".join(kbps_label(rate) for rate in speeds.rates)
    detail = (
        f"Cache: {summary['cache_clearing']}; positioning: "
        f"{summary['sample_positioning']}; C2: {summary['c2_support']}; "
        f"overread: {result.overread.outcome.value if result.overread else 'n/a'}; "
        f"speeds: {rates}"
    )
    if result.lead_out_method is not None:
        detail += f"; lead-out with {result.lead_out_method.label}"
    return Outcome(Status.PASSED, detail, facts)


def detect_features(context: CheckContext, cancel: CancellationToken) -> Outcome:
    return run_detection(context, cancel, vendor=False)


def detect_features_vendor(context: CheckContext, cancel: CancellationToken) -> Outcome:
    return run_detection(context, cancel, vendor=True)


SPEED_NOTE = (
    "Detection sets each read speed in turn to find the selectable ones, "
    "then returns the drive to its automatic speed."
)

TESTS = (
    DriveTest(
        key="detect-features",
        group=Group.DETECTION,
        name="Detect Read Features",
        description=(
            "Speeds, C2, caching, accurate stream and overread, as Drive "
            "Options detects them. Takes minutes."
        ),
        run=detect_features,
        safety=Safety.CHANGES_DRIVE,
        confirmation=SPEED_NOTE,
    ),
    DriveTest(
        key="detect-features-vendor",
        group=Group.DETECTION,
        name="Detect Read Features with D8 lead-out",
        description=(
            "As Detect Read Features, also trying D8 past the lead-out when "
            "the drive's command cannot read there."
        ),
        run=detect_features_vendor,
        safety=Safety.CHANGES_DRIVE,
        confirmation=(
            f"{SPEED_NOTE} If the drive cannot read past the lead-out, the "
            "vendor command D8 is tried there; on Linux this asks for an "
            "administrator password through pkexec."
        ),
    ),
)
