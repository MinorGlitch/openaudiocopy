"""Captured compatibility logs and fixed checksum vectors."""

import hashlib
import json
import re
from pathlib import Path

import pytest

from openaudiocopy.outputs.log_checksum import append_checksum, checksum
from openaudiocopy.outputs.logfile import report_bytes

FIXTURES = Path(__file__).with_name("fixtures") / "log_checksum"
VECTORS = json.loads((FIXTURES / "vectors.json").read_text())["vectors"]


@pytest.mark.parametrize("vector", VECTORS)
def test_original_helper_vectors(vector: dict[str, str]) -> None:
    assert checksum(vector["text"]) == vector["checksum"]


@pytest.mark.parametrize(
    ("filename", "sha256", "sections"),
    [
        (
            "eac-single.utf16",
            "c6ec0f11f3ea6b65651cf3c0242818cc43676e1cb42f4d33f77edca650437667",
            1,
        ),
        (
            "eac-appended.utf16",
            "3366efe2d05de49706ef870265ab140d54e717789b6389e8e60fb3026ba0ffab",
            2,
        ),
    ],
)
def test_captured_eac_logs(filename: str, sha256: str, sections: int) -> None:
    data = (FIXTURES / filename).read_bytes()
    assert hashlib.sha256(data).hexdigest() == sha256
    text = data.decode("utf-16-le")
    body = ""
    seen = 0
    for line in text.split("\n"):
        if line.startswith("-----"):
            body = ""
        elif line.startswith("===="):
            expected = re.search(r"[0-9A-F]{64}", line)
            assert expected is not None
            assert checksum(body) == expected[0]
            assert checksum(body + "altered") != expected[0]
            seen += 1
        else:
            body += line + "\n"
    assert seen == sections


def test_checksum_section_uses_eac_framing_and_covers_extensions() -> None:
    text = "OpenAudioCopy\r\n\r\nEnd of status report\r\n\r\n---- CTDB\r\nResults\r\n"
    signed = append_checksum(text)
    body, suffix = signed.split("\n\n==== Log checksum ")

    assert suffix == checksum(text) + " ====\n"
    assert checksum(body) == checksum(text)
    assert checksum(body.replace("Results", "Different")) != checksum(text)
    assert signed.startswith("OpenAudioCopy\n")
    assert report_bytes(signed).decode("utf-16") == signed.replace("\n", "\r\n")


def test_a_signed_native_report_cannot_have_an_unprotected_nul_tail() -> None:
    with pytest.raises(ValueError, match="NUL"):
        append_checksum("Visible\0unprotected")


def test_spaces_and_unicode_separators_are_not_line_endings() -> None:
    assert checksum("ab") != checksum("a b")
    assert checksum("ab") != checksum("a\u2028b")
    assert checksum("ab") != checksum("a\u2029b")
    assert checksum("ab") == checksum("a\r\n\ufeff\ufffeb")
