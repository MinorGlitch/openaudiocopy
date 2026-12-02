"""Bounded SOAP messages; credentials never enter cached responses or errors."""

from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

from openaudiocopy.external.http import Response
from openaudiocopy.metadata.errors import (
    MetadataAccountRejected,
    MetadataConfigurationError,
    MetadataLookupError,
)

ENDPOINT = "https://gdwebservice.getdigitaldata.com/GD3.asmx"
NAMESPACE = "https://gdwebservice.getdigitaldata.com/GD3"
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
MAX_RESPONSE_BYTES = 24 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class GD3Credentials:
    username: str = field(repr=False)
    password: str = field(repr=False)

    def __post_init__(self) -> None:
        for value in (self.username, self.password):
            if (
                not isinstance(value, str)
                or not value
                or len(value) > 1024
                or any(ord(character) < 32 for character in value)
            ):
                raise MetadataConfigurationError(
                    "Enter your GD3 username and password."
                )


def is_nil(element: ET.Element) -> bool:
    value = element.get("{http://www.w3.org/2001/XMLSchema-instance}nil", "false")
    if value not in ("true", "false", "1", "0"):
        raise ValueError("GD3 returned an invalid nil marker")
    if value in ("false", "0"):
        return False
    if len(element) or (element.text or "").strip():
        raise ValueError("GD3 returned content in a nil element")
    return True


def child(parent: ET.Element, name: str) -> ET.Element | None:
    matches = parent.findall(f"{{{NAMESPACE}}}{name}")
    if len(matches) > 1:
        raise ValueError(f"GD3 returned duplicate {name} fields")
    return matches[0] if matches else None


def text(parent: ET.Element, name: str) -> str:
    element = child(parent, name)
    if element is not None and len(element):
        raise ValueError(f"GD3 returned an invalid {name}")
    value = "" if element is None else element.text or ""
    if len(value) > 4096 or "\0" in value:
        raise ValueError("GD3 metadata text exceeds the supported size")
    return value


def integer(parent: ET.Element, name: str, *, minimum: int = 0) -> int:
    value = text(parent, name)
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise ValueError(f"GD3 returned an invalid {name}")
    result = int(value)
    if not minimum <= result <= 2**31 - 1:
        raise ValueError(f"GD3 returned an invalid {name}")
    return result


def document(data: bytes) -> ET.Element:
    if not data or len(data) > MAX_RESPONSE_BYTES:
        raise ValueError("GD3 response exceeds the supported size")
    try:
        xml = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("GD3 returned invalid UTF-8 XML") from error
    if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper() or "\0" in xml:
        raise ValueError("GD3 returned unsupported XML declarations")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as error:
        raise ValueError("GD3 returned invalid XML") from error
    if root.tag != f"{{{SOAP}}}Envelope":
        raise ValueError("GD3 returned an invalid SOAP envelope")

    count = 0
    pending = [(root, 0)]
    while pending:
        element, depth = pending.pop()
        count += 1
        if count > 20_000 or depth > 16:
            raise ValueError("GD3 response exceeds the supported structure")
        pending.extend((item, depth + 1) for item in element)
    return root


def result(data: bytes, operation: str) -> tuple[ET.Element | None, int]:
    root = document(data)
    bodies = root.findall(f"{{{SOAP}}}Body")
    if len(bodies) != 1 or len(bodies[0]) != 1:
        raise ValueError("GD3 returned an invalid SOAP body")
    response = bodies[0][0]
    if response.tag != f"{{{NAMESPACE}}}{operation}Response":
        raise ValueError("GD3 returned a response for another operation")

    request_id = 0
    headers = root.findall(f"{{{SOAP}}}Header")
    if len(headers) > 1:
        raise ValueError("GD3 returned duplicate SOAP headers")
    if headers:
        auth = child(headers[0], "AuthHeader")
        if auth is not None and child(auth, "RequestID") is not None:
            request_id = integer(auth, "RequestID")
    return child(response, operation + "Result"), request_id


def prepare_response(response: Response) -> Response:
    """Handle safe fault messages and remove echoed authentication before caching."""
    if response.status not in (200, 500) or not response.body:
        return response
    root = document(response.body)
    fault = root.find(f"{{{SOAP}}}Body/{{{SOAP}}}Fault")
    if fault is not None:
        message = " ".join(fault.itertext()).casefold()
        if any(
            word in message for word in ("username", "password", "credential", "login")
        ):
            raise MetadataAccountRejected(
                "GD3 did not accept this account. Check the username and password. "
                "An account bought through EAC also needs EAC compatibility mode "
                "in GD3 Options."
            )
        if any(word in message for word in ("exceed", "quota", "credit", "evaluation")):
            raise MetadataLookupError(
                "No GD3 lookups remain for this account. Check your GD3 account."
            )
        raise MetadataLookupError("GD3 could not complete this lookup.")

    # MatchCDID has an in/out authentication header. Only its request identifier
    # is needed for RetrieveAlbum; the server may echo the password alongside it.
    for header in root.findall(f"{{{SOAP}}}Header"):
        auth = child(header, "AuthHeader")
        request_id = None
        if auth is not None and child(auth, "RequestID") is not None:
            request_id = integer(auth, "RequestID")
        header.clear()
        if request_id is not None:
            safe_auth = ET.SubElement(header, f"{{{NAMESPACE}}}AuthHeader")
            ET.SubElement(safe_auth, f"{{{NAMESPACE}}}RequestID").text = str(request_id)
    return Response(response.status, ET.tostring(root, encoding="utf-8"))


def request_body(
    operation: str,
    parameters: tuple[tuple[str, str], ...],
    credentials: GD3Credentials,
    request_id: int,
    *,
    eac_subscription: bool = False,
) -> bytes:
    root = ET.Element(f"{{{SOAP}}}Envelope")
    header = ET.SubElement(root, f"{{{SOAP}}}Header")
    auth = ET.SubElement(header, f"{{{NAMESPACE}}}AuthHeader")
    for name, value in (
        ("Username", credentials.username),
        ("Password", credentials.password),
    ):
        ET.SubElement(auth, f"{{{NAMESPACE}}}{name}").text = value
    if eac_subscription:
        ET.SubElement(auth, f"{{{NAMESPACE}}}ProductCode").text = "EACCDRipper"
    ET.SubElement(auth, f"{{{NAMESPACE}}}RequestID").text = str(request_id)

    body = ET.SubElement(root, f"{{{SOAP}}}Body")
    method = ET.SubElement(body, f"{{{NAMESPACE}}}{operation}")
    for name, value in parameters:
        ET.SubElement(method, f"{{{NAMESPACE}}}{name}").text = value
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
