"""Whether the drive returns C2 error pointers with its audio.

As in EAC, this shows that the read path delivers the pointers. It does not
show that they mark every error; using them is the user's choice.
"""

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .io import Samples
from .model import Finding, Outcome, unknown


def detect_support(samples: Samples) -> Finding:
    try:
        samples.probe_targets(c2=True)
    except DeviceError as error:
        if error.code == DeviceErrorCode.UNSUPPORTED:
            return Finding(Outcome.NO, "The read path rejected C2 commands")
        if error.code == DeviceErrorCode.INVALID_RESPONSE:
            return unknown(f"C2 payload failed validation: {error}")
        raise
    return Finding(
        Outcome.YES, "Three reads returned complete PCM and C2 pointer payloads", 3
    )
