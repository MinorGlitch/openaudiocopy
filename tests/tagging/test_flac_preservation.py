import struct
from pathlib import Path
from urllib.parse import urljoin

import pytest
from encoding.helpers import PNG
from mutagen.flac import FLAC, Picture

from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit
from tagging.helpers import read_prefix_tags


@pytest.fixture
def flac_file(tagged_file: Path) -> Path:
    if tagged_file.suffix != ".flac":
        pytest.skip("FLAC input")
    return tagged_file


def metadata_blocks(data: bytes) -> tuple[list[tuple[int, bytes]], bytes]:
    result = []
    offset = 4
    while True:
        flag = data[offset]
        size = int.from_bytes(data[offset + 1 : offset + 4], "big")
        result.append((flag & 127, data[offset + 4 : offset + 4 + size]))
        offset += 4 + size
        if flag & 128:
            return result, data[offset:]


def comment_strings(body: bytes) -> tuple[bytes, list[bytes]]:
    size = struct.unpack_from("<I", body)[0]
    vendor = body[4 : 4 + size]
    count = struct.unpack_from("<I", body, 4 + size)[0]
    position = 8 + size
    values = []
    for _ in range(count):
        size = struct.unpack_from("<I", body, position)[0]
        values.append(body[position + 4 : position + 4 + size])
        position += 4 + size
    assert position == len(body)
    return vendor, values


def test_title_edit_preserves_entire_flac_comment_name_range(flac_file: Path) -> None:
    blocks, audio = metadata_blocks(flac_file.read_bytes())
    values = [b"TITLE=Original", b"CUSTOM~FIELD=Keep me", b"CUSTOM~FIELD=Again"]
    values.extend(
        f"CUSTOM{chr(code)}FIELD=value {code}".encode()
        for code in range(0x20, 0x7F)
        if code != ord("=")
    )
    vendor = b"Independent RFC 9639 fixture"
    body = (
        struct.pack("<I", len(vendor))
        + vendor
        + struct.pack("<I", len(values))
        + b"".join(struct.pack("<I", len(value)) + value for value in values)
    )
    blocks = [(kind, body if kind == 4 else data) for kind, data in blocks]
    flac_file.write_bytes(
        b"fLaC"
        + b"".join(
            bytes((kind | (128 if index == len(blocks) - 1 else 0),))
            + len(data).to_bytes(3, "big")
            + data
            for index, (kind, data) in enumerate(blocks)
        )
        + audio
    )

    token = CancellationToken()
    files = scan_files((flac_file,), token)
    assert ("CUSTOM~FIELD", "Keep me") in files[0].metadata.tags.values
    edit = TagEdit((FieldEdit("TITLE", ("Changed",)),))
    result = apply_changes(prepare_changes(files, {flac_file: edit}, token), token)
    assert result.status == "Completed", result.error

    updated, tail = metadata_blocks(flac_file.read_bytes())
    actual_vendor, actual_values = comment_strings(
        next(data for kind, data in updated if kind == 4)
    )
    assert actual_vendor == vendor
    assert actual_values == values[1:] + [b"TITLE=Changed"]
    assert tail == audio


@pytest.mark.parametrize(
    "reference", ("cover.png", "art/Front%20cover.png?size=1#front")
)
def test_moving_flac_keeps_relative_artwork_target(
    flac_file: Path, reference: str
) -> None:
    cover = flac_file.parent / (
        "cover.png" if reference == "cover.png" else "art/Front cover.png"
    )
    cover.parent.mkdir(exist_ok=True)
    cover.write_bytes(PNG)
    picture = Picture()
    picture.mime = "-->"
    picture.type = 3
    picture.desc = "Linked front cover"
    picture.width, picture.height, picture.depth = 1, 1, 24
    picture.data = reference.encode("ascii")
    source = FLAC(flac_file)
    source.add_picture(picture)
    source.save()
    original = read_prefix_tags(flac_file)
    audio = flac_file.read_bytes()[original.audio_start :]

    token = CancellationToken()
    plan = prepare_changes(
        scan_files((flac_file,), token),
        {flac_file: TagEdit((FieldEdit("TITLE", ("Changed",)),))},
        token,
        naming=NamingSettings(track="Renamed", folder="Album"),
    )
    assert any("artwork links updated" in warning for warning in plan.warnings)
    result = apply_changes(plan, token)
    assert result.status == "Completed", result.error
    destination = plan.files[0].destination
    assert ("TITLE", "Changed") in read_prefix_tags(destination).tags.values
    linked = next(p for p in FLAC(destination).pictures if p.mime == "-->")
    assert urljoin(destination.as_uri(), linked.data.decode()) == urljoin(
        flac_file.as_uri(), reference
    )
    assert (linked.type, linked.desc, linked.width, linked.height, linked.depth) == (
        3,
        picture.desc,
        1,
        1,
        24,
    )
    assert cover.read_bytes() == PNG
    assert (
        destination.read_bytes()[read_prefix_tags(destination).audio_start :] == audio
    )


@pytest.mark.parametrize(
    "reference",
    ("cover.png", "https://example.test/cover.png", "file:///covers/front.png"),
)
def test_same_folder_rename_preserves_picture_links_verbatim(
    flac_file: Path, reference: str
) -> None:
    picture = Picture()
    picture.mime = "-->"
    picture.type = 3
    picture.data = reference.encode()
    source = FLAC(flac_file)
    source.add_picture(picture)
    source.save()
    original = flac_file.read_bytes()
    token = CancellationToken()
    plan = prepare_changes(
        scan_files((flac_file,), token),
        {},
        token,
        naming=NamingSettings(track="Renamed"),
    )
    assert not plan.warnings
    result = apply_changes(plan, token)
    assert result.status == "Completed", result.error
    assert plan.files[0].destination.read_bytes() == original
