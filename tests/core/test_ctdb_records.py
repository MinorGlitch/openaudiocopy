"""Server metadata must not invalidate independent CTDB verification entries."""

import hashlib
import xml.etree.ElementTree as ET
from copy import deepcopy

import pytest
from fixtures.ctdb.helpers import RESPONSE_WITH_METADATA, drive, response

from openaudiocopy.core.verification.ctdb.disc import disc_geometry
from openaudiocopy.core.verification.ctdb.records import (
    MAX_DATABASE_BYTES,
    NAMESPACE,
    parse_database,
)


@pytest.mark.parametrize(
    "metadata",
    [
        b"<metadata/>",
        b'<metadata source="fixture"><release title="Ignored"/></metadata>',
        b"<metadata><entry/></metadata>",
    ],
)
@pytest.mark.parametrize("before_entries", [False, True])
def test_recognized_metadata_is_ignored(metadata: bytes, before_entries: bool) -> None:
    body = RESPONSE_WITH_METADATA.replace(b"<metadata/>", metadata)
    if before_entries:
        body = body.replace(metadata, b"").replace(b">", b">" + metadata, 1)

    disc = disc_geometry(drive().layout)
    result = parse_database(body, disc)
    assert result.entries == parse_database(response(), disc).entries
    assert result.source_sha256 == hashlib.sha256(body).hexdigest()


def _response_with_entries(count: int) -> bytes:
    root = ET.fromstring(RESPONSE_WITH_METADATA)
    template = root[0]
    root.remove(template)
    for identifier in range(1, count + 1):
        entry = deepcopy(template)
        entry.set("id", str(identifier))
        root.insert(identifier - 1, entry)
    return ET.tostring(root)


@pytest.mark.parametrize("count", [118, 512])
def test_metadata_does_not_discard_entries_or_count_as_one(count: int) -> None:
    result = parse_database(
        _response_with_entries(count), disc_geometry(drive().layout)
    )
    assert [entry.identifier for entry in result.entries] == list(range(1, count + 1))


@pytest.mark.parametrize(
    "replacement",
    [
        b"<unexpected/>",
        b'<metadata xmlns="urn:unrecognized"/>',
        b'<metadata xmlns=""/>',
    ],
)
def test_other_top_level_elements_remain_invalid(replacement: bytes) -> None:
    with pytest.raises(ValueError, match="Unexpected content"):
        parse_database(
            RESPONSE_WITH_METADATA.replace(b"<metadata/>", replacement),
            disc_geometry(drive().layout),
        )


@pytest.mark.parametrize(
    "replacement",
    [
        (b'confidence="9"', b'confidence="-1"'),
        (b'toc="0:20:83"', b'toc="0:21:83"'),
        (b'stride="5880"', b'stride="1"'),
        (b'toc="0:20:83"/>', b'toc="0:20:83"><metadata/></entry>'),
    ],
)
def test_metadata_does_not_hide_invalid_entries(
    replacement: tuple[bytes, bytes],
) -> None:
    with pytest.raises(ValueError):
        parse_database(
            RESPONSE_WITH_METADATA.replace(*replacement), disc_geometry(drive().layout)
        )


def test_response_limits_still_include_ignored_metadata() -> None:
    disc = disc_geometry(drive().layout)
    with pytest.raises(ValueError, match="entry structure"):
        parse_database(_response_with_entries(513), disc)

    oversized = RESPONSE_WITH_METADATA.replace(
        b"<metadata/>", b"<metadata>" + b"x" * MAX_DATABASE_BYTES + b"</metadata>"
    )
    with pytest.raises(ValueError, match="size"):
        parse_database(oversized, disc)

    too_many = RESPONSE_WITH_METADATA.replace(
        b"<metadata/>", b"<metadata>" + b"<release/>" * 2048 + b"</metadata>"
    )
    with pytest.raises(ValueError, match="too many elements"):
        parse_database(too_many, disc)


def test_metadata_without_entries_is_an_empty_database() -> None:
    body = f'<ctdb xmlns="{NAMESPACE}"><metadata/></ctdb>'.encode()
    assert parse_database(body, disc_geometry(drive().layout)).entries == ()
