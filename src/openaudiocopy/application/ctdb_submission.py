"""Send a finished rip to CTDB, after the user's review when they want one.

This follows the CUETools client's sequence: confirm each existing entry the
rip matches, or offer the rip as a new entry; when the server answers that it
needs recovery data, post again with the recovery file attached. A rip the
server would refuse as a new entry for its low quality is not sent at all.
"""

import base64
import hashlib
import platform
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.verification.ctdb.submission import (
    LANES,
    MAX_SYNDROMES,
    MINIMUM_NEW_QUALITY,
    PlannedSubmission,
    ReplyStatus,
    SubmissionDetails,
    SubmissionRequest,
    SubmissionResult,
    SubmissionState,
    submission_fields,
)
from openaudiocopy.external.ctdb.submission import CTDBSubmitClient
from openaudiocopy.external.http import TransportError


@dataclass(frozen=True, slots=True)
class SubmissionPreview:
    """What a review shows: every form the rip would post first."""

    disc_id: str
    forms: tuple[tuple[tuple[str, str], ...], ...]
    # The recovery file CTDB may ask for afterwards, at most this many bytes.
    recovery_bytes: int


type SubmissionReview = Callable[[SubmissionPreview, CancellationToken], bool]


class CTDBSubmissionService:
    def __init__(
        self,
        client: CTDBSubmitClient,
        *,
        user_id: str,
        drive_name: str,
        review: SubmissionReview | None = None,
    ) -> None:
        self.client = client
        self.user_id = user_id
        self.drive_name = drive_name
        self.review = review

    def __call__(
        self, request: SubmissionRequest, cancel: CancellationToken
    ) -> SubmissionResult:
        new_entry = request.planned[0].confirm_entry is None
        if new_entry and request.quality < MINIMUM_NEW_QUALITY:
            return SubmissionResult(
                SubmissionState.SKIPPED,
                f"The rip's quality, {request.quality}, is below the "
                f"{MINIMUM_NEW_QUALITY} CTDB needs for a new entry",
            )

        forms = tuple(
            self._fields(request, planned, MAX_SYNDROMES, recovery=False)
            for planned in request.planned
        )
        if self.review is not None:
            preview = SubmissionPreview(
                request.disc_id, forms, LANES * MAX_SYNDROMES * 2
            )
            if not self.review(preview, cancel):
                return SubmissionResult(
                    SubmissionState.DECLINED, "You chose not to send this rip"
                )

        messages = []
        accepted = False
        try:
            for planned, fields in zip(request.planned, forms, strict=True):
                reply = self.client.submit(fields, None, cancel)
                if reply.status == ReplyStatus.PARITY_NEEDED:
                    npar = min(MAX_SYNDROMES, reply.npar)
                    reply = self.client.submit(
                        self._fields(request, planned, npar, recovery=True),
                        request.recovery(planned.offset, npar),
                        cancel,
                    )
                messages.append(reply.message)
                accepted |= reply.status == ReplyStatus.SUCCESS
        except TransportError as error:
            return SubmissionResult(SubmissionState.FAILED, str(error))

        state = SubmissionState.SENT if accepted else SubmissionState.REFUSED
        return SubmissionResult(state, ", ".join(messages))

    def _fields(
        self,
        request: SubmissionRequest,
        planned: PlannedSubmission,
        npar: int,
        *,
        recovery: bool,
    ) -> tuple[tuple[str, str], ...]:
        # A confirmation adds one to an entry's count, whatever the rip's own
        # AccurateRip confidence.
        confidence = 1 if planned.confirm_entry is not None else request.confidence
        details = SubmissionDetails(
            confidence=confidence,
            quality=request.quality,
            user_id=self.user_id,
            drive_name=self.drive_name,
            artist=request.artist,
            title=request.title,
        )
        return submission_fields(
            planned.read,
            details,
            npar=npar,
            newest_entry=request.newest_entry,
            confirm_entry=planned.confirm_entry,
            recovery=recovery,
        )


def ctdb_drive_name(model: str) -> str:
    """The drive as CTDB knows drives: the vendor, " - ", then the product.

    The server accepts a submission only from a drive model it recognizes, by
    its vendor name followed by that separator.
    """
    vendor, _, product = " ".join(model.split()).partition(" ")
    return f"{vendor} - {product}" if product else vendor


def hardware_user_id() -> str:
    """A hash of this computer's name and its system identifier.

    CTDB uses it to refuse a second confirmation of an entry from the same
    person. The CUETools client sends a hash of hardware identifiers too; this
    one is OpenAudioCopy's own and reveals neither value.
    """
    identity = "\n".join(
        ("OpenAudioCopy CTDB user ID", platform.node(), _machine_identifier())
    )
    digest = hashlib.sha256(identity.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _machine_identifier() -> str:
    try:
        if sys.platform == "win32":
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography"
            ) as key:
                return str(winreg.QueryValueEx(key, "MachineGuid")[0])
        if sys.platform == "darwin":
            output = subprocess.run(
                ("ioreg", "-rd1", "-c", "IOPlatformExpertDevice"),
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            ).stdout
            for line in output.splitlines():
                if "IOPlatformUUID" in line:
                    return line.split("=", 1)[1].strip().strip('"')
            return ""
        for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            text = Path(path).read_text(encoding="ascii").strip()
            if text:
                return text
    except OSError, subprocess.SubprocessError, UnicodeError, IndexError:
        pass
    return ""
