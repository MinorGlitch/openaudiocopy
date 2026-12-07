"""Send a CTDB submission as the CUETools client posts it.

A submission is a multipart form posted to the database's submit page, with
the recovery file attached when the server asked for it. It goes straight to
the transport: a submission is never cached or answered from a cache.
"""

import platform
import secrets

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.release import installed_version
from openaudiocopy.core.verification.ctdb.submission import (
    MAX_REPLY_BYTES,
    CTDBReply,
    parse_reply,
)

from ..http import HttpTransport, Request, TransportError

SUBMIT_URL = "https://db.cue.tools/submit2.php"


def user_agent(drive_name: str) -> str:
    """OpenAudioCopy's own name, the system and the drive, in the order the
    CUETools client sends its own."""
    system = f"{platform.system()} {platform.release()}".strip() or "unknown"
    agent = f"OpenAudioCopy {installed_version()} ({system})"
    if drive_name:
        agent += f" ({drive_name})"
    return agent.encode("ascii", "replace").decode("ascii")


class CTDBSubmitClient:
    def __init__(
        self, transport: HttpTransport, drive_name: str, url: str = SUBMIT_URL
    ) -> None:
        self.transport = transport
        self.url = url
        self.user_agent = user_agent(drive_name)

    def submit(
        self,
        fields: tuple[tuple[str, str], ...],
        recovery: bytes | None,
        cancel: CancellationToken,
    ) -> CTDBReply:
        body, content_type = multipart(fields, recovery)
        response = self.transport.send(
            Request(
                url=self.url,
                max_bytes=MAX_REPLY_BYTES,
                timeout=60.0,
                user_agent=self.user_agent,
                method="POST",
                body=body,
                headers=(("Content-Type", content_type),),
            ),
            cancel,
        )
        if response.status != 200:
            raise TransportError(f"CTDB returned HTTP {response.status}")
        try:
            return parse_reply(response.body)
        except ValueError as error:
            raise TransportError(str(error)) from error


def multipart(
    fields: tuple[tuple[str, str], ...], recovery: bytes | None
) -> tuple[bytes, str]:
    """A multipart/form-data body, with the recovery file named as the CUETools
    client names it."""
    boundary = "----OpenAudioCopy" + secrets.token_hex(12)
    parts = []
    for name, value in fields:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
            f"\r\n\r\n{value}\r\n".encode()
        )
    if recovery is not None:
        parts.append(
            (
                f"--{boundary}\r\nContent-Disposition: form-data; "
                'name="parityfile"; filename="data.bin"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n"
            ).encode()
            + recovery
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"
