"""Read commands: each method of Drive Options, and Autodetect read command.

Every method reads the same sectors as MMC 1, the command OAC uses unless
another is chosen, and its audio is compared with that reference. Density and
the vendor commands change the drive's block mode or need administrator
rights, so they run only after confirmation.
"""

import sys
from collections.abc import Sequence
from contextlib import suppress

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.read_command import (
    DEFAULT_METHOD,
    DENSITY_METHODS,
    VENDOR_METHODS,
    ReadCommand,
    ReadMethod,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.audio import decode_audio, swap_channels
from openaudiocopy.devices.hardware.detection.read_method import (
    PROBE_SECTORS,
    MethodDetection,
    MethodSession,
    TrialResult,
    detect_read_method,
)
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.interfaces import AudioTransfer, ByteOrder

from ..context import CheckContext
from ..model import DriveTest, Group, NotSupported, Outcome, Safety, Status
from .common import digest, probe_start

# Results of one method's read compared with MMC 1's.
SAME_AUDIO = "same audio as MMC 1"
# Without an MMC 1 reading to compare with: whether the method read audio.
READ_AUDIO = "read audio (MMC 1 refused, nothing to compare)"
READ_SILENCE = "read only silence (MMC 1 refused, nothing to compare)"
BIG_ENDIAN = "same audio with bytes swapped (Big Endian)"
SWAPPED_CHANNELS = "same audio with channels swapped"
OTHER_AUDIO = "different audio"
REFUSED = "refused"


def method_name(method: ReadMethod) -> str:
    """The method's Drive Options label; the three Density forms by number."""
    if method.density:
        return f"Density {DENSITY_METHODS.index(method) + 1}"
    return method.label


def compare_audio(reference: bytes, audio: bytes) -> str:
    """How a method's audio relates to MMC 1's, with EAC's two layout fixes."""
    if audio == reference:
        return SAME_AUDIO

    count = SectorCount(len(audio) // 2352)
    if count and len(audio) == len(reference):
        swapped, _ = decode_audio(
            AudioTransfer(audio, byte_order=ByteOrder.BIG), count, c2=False
        )
        if swapped == reference:
            return BIG_ENDIAN
        if swap_channels(audio, None)[0] == reference:
            return SWAPPED_CHANNELS
    return OTHER_AUDIO


def probe_sectors(drive: HardwareDrive) -> SectorCount:
    """Autodetect's 27 sectors, or fewer for a drive whose transfers are smaller."""
    return SectorCount(min(PROBE_SECTORS, drive.info.max_read_sectors))


def reference_read(
    context: CheckContext,
    session: MethodSession,
    start: SectorAddress,
    count: SectorCount,
    cancel: CancellationToken,
) -> bytes | None:
    """MMC 1's audio at the probe position, or None when the drive refuses it."""
    try:
        session.use_read_method(DEFAULT_METHOD, cancel)
        reference = session.read(start, count, cancel).pcm
    except DeviceError as error:
        if error.code in (DeviceErrorCode.MEDIA_CHANGED, DeviceErrorCode.NO_MEDIA):
            raise
        context.log(f"MMC 1 refused, so nothing to compare with: {error}")
        return None
    context.log(f"MMC 1 read {count} sectors at {start}")
    return reference


def read_with_methods(
    context: CheckContext,
    methods: Sequence[ReadMethod],
    cancel: CancellationToken,
) -> dict[ReadMethod, str]:
    """Read the probe sectors with MMC 1, then with each method in one session."""
    drive = context.require_drive(cancel)
    start = probe_start(drive.layout)
    count = probe_sectors(drive)
    results: dict[ReadMethod, str] = {}
    with drive.inspect(cancel) as session:
        reference = reference_read(context, session, start, count, cancel)
        for method in methods:
            cancel.check()
            try:
                session.use_read_method(method, cancel)
                audio = session.read(start, count, cancel).pcm
            except DeviceError as error:
                if error.code in (
                    DeviceErrorCode.MEDIA_CHANGED,
                    DeviceErrorCode.NO_MEDIA,
                ):
                    raise
                results[method] = f"{REFUSED}: {error}"
            else:
                if reference is not None:
                    results[method] = compare_audio(reference, audio)
                elif audio.count(0) == len(audio):
                    results[method] = READ_SILENCE
                else:
                    results[method] = READ_AUDIO
                if results[method] == OTHER_AUDIO:
                    results[method] += f" (sha256 {digest(audio)})"
            context.log(f"Read command {method_name(method)}: {results[method]}")
        # Leave the session with the drive's ordinary command; closing the
        # connection also returns a Density switch to the former block mode.
        with suppress(DeviceError):
            session.use_read_method(DEFAULT_METHOD, cancel)
    return results


def method_test(method: ReadMethod) -> DriveTest:
    def run(context: CheckContext, cancel: CancellationToken) -> Outcome:
        results = read_with_methods(context, (method,), cancel)
        result = results[method]
        facts = {"method": method.value, "result": result}
        sentence = result[0].upper() + result[1:]
        if result.startswith(REFUSED):
            raise NotSupported(sentence)
        if result in (SAME_AUDIO, READ_AUDIO):
            return Outcome(Status.PASSED, sentence, facts)
        return Outcome(Status.FAILED, sentence, facts)

    return DriveTest(
        key=f"read-method-{method.value}",
        group=Group.READ_COMMANDS,
        name=f"Read with {method.label}",
        description=f"Reads with Read command {method.label}; compares with MMC 1.",
        run=run,
    )


def several_methods_outcome(
    results: dict[ReadMethod, str],
) -> Outcome:
    facts = {method.value: result for method, result in results.items()}
    lines = "; ".join(
        f"{method_name(method)}: {result}" for method, result in results.items()
    )
    matching = [
        method
        for method, result in results.items()
        if result in (SAME_AUDIO, READ_AUDIO)
    ]
    # The steps above the result already list each command's answer.
    names = ", ".join(method_name(method) for method in matching)
    if matching:
        summary = f"{len(matching)} of {len(results)} read audio: {names}"
        return Outcome(Status.PASSED, summary, facts)
    if all(result.startswith(REFUSED) for result in results.values()):
        summary = f"The drive refused all {len(results)} commands"
        return Outcome(Status.NOT_SUPPORTED, summary, facts)
    return Outcome(Status.FAILED, lines, facts)


def density_reads(context: CheckContext, cancel: CancellationToken) -> Outcome:
    results = read_with_methods(context, DENSITY_METHODS, cancel)
    outcome = several_methods_outcome(results)

    # A new session reads as before: the block mode must be restored.
    drive = context.require_drive(cancel)
    start = probe_start(drive.layout)
    count = probe_sectors(drive)
    with drive.inspect(cancel) as session:
        restored = reference_read(context, session, start, count, cancel) is not None
    if restored:
        return Outcome(
            outcome.status,
            f"{outcome.detail}. MMC 1 reads again afterwards",
            outcome.facts,
        )
    return outcome


def vendor_reads(context: CheckContext, cancel: CancellationToken) -> Outcome:
    # Autodetect's order: D4 before D8, which can hang drives that expect D4.
    order = ReadCommand.AUTODETECT.candidates(vendor=True)
    methods = tuple(method for method in order if method in VENDOR_METHODS)
    return several_methods_outcome(read_with_methods(context, methods, cancel))


def detection_outcome(detection: MethodDetection) -> Outcome:
    trials = {trial.method.value: trial.result.value for trial in detection.trials}
    reasons = {trial.method.value: trial.reason for trial in detection.trials}
    facts = {
        "method": detection.method.value if detection.method else None,
        "trials": trials,
        "reasons": reasons,
    }
    tried = ", ".join(
        f"{method_name(trial.method)}: {trial.result.value}"
        for trial in detection.trials
    )
    if detection.method is None:
        return Outcome(Status.FAILED, f"No command read audio ({tried})", facts)

    found = next(t for t in detection.trials if t.method == detection.method)
    detail = f"Read command {method_name(detection.method)} ({tried})"
    if found.result == TrialResult.SILENCE:
        detail += "; only silence at the probe positions"
    return Outcome(Status.PASSED, detail, facts)


def autodetect(
    context: CheckContext,
    candidates: tuple[ReadMethod, ...],
    cancel: CancellationToken,
) -> Outcome:
    drive = context.require_drive(cancel)
    with drive.inspect(cancel) as session:
        detection = detect_read_method(
            session,
            candidates,
            cancel,
            lambda method: context.log(f"Trying Read command {method_name(method)}"),
        )
    return detection_outcome(detection)


def autodetect_standard(context: CheckContext, cancel: CancellationToken) -> Outcome:
    candidates = tuple(
        method
        for method in ReadCommand.AUTODETECT.candidates(vendor=False)
        if not method.density
    )
    return autodetect(context, candidates, cancel)


def autodetect_all(context: CheckContext, cancel: CancellationToken) -> Outcome:
    candidates = ReadCommand.AUTODETECT.candidates(vendor=True)
    return autodetect(context, candidates, cancel)


def _vendor_prompt() -> str:
    if sys.platform == "linux":
        return " Linux asks for an administrator password."
    return ""


STANDARD_METHODS = (
    ReadMethod.MMC_1,
    ReadMethod.MMC_2,
    ReadMethod.MMC_3,
    ReadMethod.MMC_4,
    ReadMethod.READ_10,
)

TESTS = (
    *(method_test(method) for method in STANDARD_METHODS),
    DriveTest(
        key="autodetect-standard",
        group=Group.READ_COMMANDS,
        name="Autodetect read command (MMC, Read10)",
        description=(
            "Runs Autodetect read command with the standard commands only, "
            "without Density."
        ),
        run=autodetect_standard,
    ),
    DriveTest(
        key="read-density",
        group=Group.READ_COMMANDS,
        name="Read with Density",
        description=(
            "Switches the block mode with MODE SELECT, reads with the three "
            "Density forms and restores the former mode."
        ),
        run=density_reads,
        safety=Safety.CHANGES_DRIVE,
        confirmation="Switches the drive to audio blocks with MODE SELECT, then back.",
    ),
    DriveTest(
        key="read-vendor",
        group=Group.READ_COMMANDS,
        name="Read with vendor commands (D4, D5, D8)",
        description=(
            "Reads with the vendor commands in Autodetect's order; another "
            "maker's drive may misread them."
        ),
        run=vendor_reads,
        safety=Safety.CHANGES_DRIVE,
        confirmation=(
            "Sends the vendor commands D4, D5 and D8. Some drives hang on a "
            "command they don't know." + _vendor_prompt()
        ),
    ),
    DriveTest(
        key="autodetect-all",
        group=Group.READ_COMMANDS,
        name="Autodetect read command (all, with vendor)",
        description=(
            "Runs Autodetect read command with every candidate, including "
            "Density and the vendor commands."
        ),
        run=autodetect_all,
        safety=Safety.CHANGES_DRIVE,
        confirmation=(
            "May switch the block mode and send vendor commands." + _vendor_prompt()
        ),
    ),
)
