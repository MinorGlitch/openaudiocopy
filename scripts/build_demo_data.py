"""Freeze synthetic service responses. Run explicitly when demo PCM/geometry changes.

These exercise application plumbing, not independent algorithm conformance (which
has separate upstream fixtures). Runtime never derives expected checksums from
possibly damaged reads. No network or .NET runtime is involved.
"""

import base64
import hashlib
import json
import struct
from pathlib import Path
from urllib.parse import urlencode
from uuid import NAMESPACE_URL, uuid5

from PIL import Image, ImageDraw

from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.pcm.accuraterip import AccurateRipChecksums
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.disc import disc_geometry, lookup_toc
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import ALBUMS, ARTIST, TITLES, Album
from openaudiocopy.external.lrclib.search import DEFAULT_SERVER, search_url
from openaudiocopy.external.musicbrainz.disc import disc_id as musicbrainz_id

ROOT = Path(__file__).resolve().parents[1] / "src/openaudiocopy/demo/data"


def build(album: Album) -> None:
    print(f"Generating {album.key}…", flush=True)
    layout = album.layout
    source = AlbumPcm(layout)
    geometry = disc_geometry(layout)
    ctdb = CTDBAccumulator(geometry)
    pcm_hash = hashlib.sha256()
    for start in range(
        geometry.start_sector, geometry.start_sector + geometry.sectors, 64
    ):
        count = min(64, geometry.start_sector + geometry.sectors - start) * 588
        pcm = source.read(SampleFramePosition(start * 588), SampleFrameCount(count))
        pcm_hash.update(pcm)
        ctdb.update(start * 588, pcm, observed=True)
    planes = [bytearray() for _ in range(16)]
    for lane in range(11760):
        for plane, value in zip(planes, ctdb.column(0, lane), strict=True):
            plane.extend(struct.pack("<H", value))
    recovery = b"".join(planes)
    syndrome = base64.b64encode(struct.pack("<16H", *ctdb.syndrome(0))).decode()
    xml = (
        '<ctdb xmlns="http://db.cuetools.net/ns/mmd-1.0#">'
        f'<entry id="1" confidence="12" crc32="{ctdb.crc(0):08X}" '
        f'npar="16" stride="5880" syndrome="{syndrome}" '
        f'hasparity="/demo/{album.key}/recovery" toc="{lookup_toc(layout)}"/>'
        "<metadata/></ctdb>"
    ).encode()
    identity = disc_id(layout)
    header = struct.pack(
        "<BIII", identity.tracks, identity.id1, identity.id2, identity.cddb
    )
    v1, v2 = bytearray(header), bytearray(header)
    for index, track in enumerate(layout.tracks[: identity.tracks]):
        checks = AccurateRipChecksums(
            track.frames, first=index == 0, last=index == identity.tracks - 1
        )
        for start in range(track.start, track.end, 64):
            pcm = source.read(
                SampleFramePosition(start * 588),
                SampleFrameCount(min(64, track.end - start) * 588),
            )
            checks.update(pcm)
        probe = source.read(
            SampleFramePosition((track.start + 450) * 588), SampleFrameCount(588)
        )
        offset_crc = (
            sum(
                i * word for i, (word,) in enumerate(struct.iter_unpack("<I", probe), 1)
            )
            & 0xFFFFFFFF
        )
        digest = checks.digest()
        v1.extend(struct.pack("<BII", 12, digest.v1, offset_crc))
        v2.extend(struct.pack("<BII", 12, digest.v2, offset_crc))

    entries: list[dict[str, str | int]] = []

    def response(namespace: str, url: str, suffix: str, body: bytes) -> None:
        filename = f"{album.key}.{suffix}"
        (ROOT / filename).write_bytes(body)
        entries.append(
            {
                "namespace": namespace,
                "url": url,
                "file": filename,
                "status": 200,
                "sha256": hashlib.sha256(body).hexdigest(),
            }
        )

    response(
        "accuraterip-disc-v1",
        f"https://www.accuraterip.com/accuraterip/{identity.relative_path}",
        "ar.bin",
        bytes(v1 + v2),
    )
    query = urlencode(
        {
            "version": 3,
            "ctdb": 1,
            "fuzzy": 0,
            "metadata": "none",
            "toc": lookup_toc(layout),
        }
    )
    response(
        "ctdb-verification-v1",
        f"https://db.cue.tools/lookup2.php?{query}",
        "ctdb.xml",
        xml,
    )
    response(
        "ctdb-recovery-v1",
        f"https://db.cue.tools/demo/{album.key}/recovery",
        "recovery.bin",
        recovery,
    )
    offset = (
        struct.pack("<h", 0)
        + b"OpenAudioCopy Virtual CD\0".ljust(33, b"\0")
        + bytes((12,))
        + bytes(33)
    )
    response(
        "accuraterip-drives-v1",
        "https://www.accuraterip.com/accuraterip/DriveOffsets.bin",
        "offsets.bin",
        offset,
    )
    releases = []
    mbid = musicbrainz_id(layout)
    for edition, country in enumerate(("GB", "US")):
        release = str(uuid5(NAMESPACE_URL, f"openaudiocopy-demo/{album.key}/{edition}"))
        credit = [{"name": ARTIST}]
        tracks = [
            {
                "position": i,
                "title": TITLES[i - 1],
                "artist-credit": credit,
                "recording": {
                    "id": str(uuid5(NAMESPACE_URL, f"demo-recording/{album.key}/{i}"))
                },
            }
            for i in range(1, len(album.seconds) + 1)
        ]
        releases.append(
            {
                "id": release,
                "title": album.title,
                "date": "2026-04-18",
                "country": country,
                "status": "Official",
                "disambiguation": "Studio edition"
                if edition == 0
                else "Alternative artwork",
                "artist-credit": credit,
                "genres": [{"name": "Jazz"}, {"name": "Instrumental"}],
                "label-info": [
                    {
                        "catalog-number": f"OAC-{edition + 1:03d}",
                        "label": {"name": "Example Records"},
                    }
                ],
                "media": [
                    {
                        "position": 1,
                        "format": "CD",
                        "track-count": len(tracks),
                        "discs": [{"id": mbid}],
                        "tracks": tracks,
                    }
                ],
            }
        )
        images = [
            {
                "id": "1",
                "front": True,
                "types": ["Front"],
                "comment": "Original demonstration artwork",
            }
        ]
        if edition == 0:
            # A photo of the disc itself, for Print Disc Label.
            images.append(
                {"id": "2", "front": False, "types": ["Medium"], "comment": "Disc"}
            )
        listing = json.dumps({"images": images}).encode()
        response(
            "cover-art-list-v1",
            f"https://coverartarchive.org/release/{release}",
            f"cover{edition}.json",
            listing,
        )
        response(
            "cover-art-image-v1",
            f"https://coverartarchive.org/release/{release}/1-1200",
            f"cover{edition}.png",
            cover(album, edition),
        )
        if edition == 0:
            response(
                "cover-art-image-v1",
                f"https://coverartarchive.org/release/{release}/2-1200",
                f"cover{edition}.disc.png",
                disc_photo(album, edition),
            )
    query = urlencode(
        {
            "fmt": "json",
            "cdstubs": "no",
            "inc": "recordings artist-credits genres release-groups labels",
        }
    )
    response(
        "musicbrainz-disc-v1",
        f"https://musicbrainz.org/ws/2/discid/{mbid}?{query}",
        "metadata.json",
        json.dumps({"id": mbid, "releases": releases}).encode(),
    )
    (ROOT / f"{album.key}.json").write_text(
        json.dumps({"pcm_sha256": pcm_hash.hexdigest(), "responses": entries}, indent=2)
        + "\n"
    )
    print(f"Finished {album.label}", flush=True)


def cover(album: Album, edition: int) -> bytes:
    from io import BytesIO

    image = Image.new("RGB", (600, 600), "#173c4b" if edition == 0 else "#352e55")
    draw = ImageDraw.Draw(image)
    draw.ellipse((340, 90, 470, 220), fill="#efcb8c")
    draw.polygon(
        ((0, 410), (180, 230), (380, 440), (600, 320), (600, 600), (0, 600)),
        fill="#4f8a82",
    )
    draw.polygon(
        ((0, 490), (280, 370), (600, 490), (600, 600), (0, 600)), fill="#8eb5a1"
    )

    # Pillow versions encode the same pixels differently. Keep a frozen cover
    # whose pixels still match, so regeneration leaves existing albums unchanged.
    frozen = ROOT / f"{album.key}.cover{edition}.png"
    if frozen.exists():
        with Image.open(frozen) as saved:
            if saved.convert("RGB").tobytes() == image.tobytes():
                return frozen.read_bytes()

    data = BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


def disc_photo(album: Album, edition: int) -> bytes:
    """The album's cover printed on a disc, photographed a little off centre
    on a grey background, as scans of discs tend to be."""
    from io import BytesIO

    art = Image.open(BytesIO(cover(album, edition))).convert("RGB").resize((520, 520))
    image = Image.new("RGB", (600, 600), "#d8d4cc")
    draw = ImageDraw.Draw(image)
    left, top = 46, 34
    draw.ellipse((left + 6, top + 9, left + 526, top + 529), fill="#bdb9b1")
    draw.ellipse((left, top, left + 520, top + 520), fill="#c4c8ce")
    printed = Image.new("L", (520, 520), 0)
    ImageDraw.Draw(printed).ellipse((4, 4, 516, 516), fill=255)
    ImageDraw.Draw(printed).ellipse((165, 165, 355, 355), fill=0)
    image.paste(art, (left, top), printed)
    hole = (left + 195, top + 195, left + 325, top + 325)
    draw.ellipse(hole, fill="#d8d4cc", outline="#8d939b", width=2)

    frozen = ROOT / f"{album.key}.cover{edition}.disc.png"
    if frozen.exists():
        with Image.open(frozen) as saved:
            if saved.convert("RGB").tobytes() == image.tobytes():
                return frozen.read_bytes()

    data = BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


# Original lines written for the virtual albums. Most of the album is
# instrumental; one title has no record at all, and one has two versions.
LYRICS = {
    "After the Rain": (
        "The street is shining, the gutters sing\n"
        "Every window holds a borrowed light\n"
        "We wait it out beneath the awning\n"
        "And walk home slowly through the night"
    ),
    "Home Again": (
        "Leave the bags beside the door\n"
        "The kettle knows the way\n"
        "Nothing here has moved at all\n"
        "And nothing needs to stay"
    ),
}
NO_RECORD = "Last Train"


def build_lyrics() -> None:
    """Frozen LRCLIB searches for the virtual albums' titles and artist."""
    entries = []
    for number, title in enumerate(TITLES, 1):
        records = []
        if title != NO_RECORD:
            lyrics = LYRICS.get(title)
            record = {
                "id": 9000 + number,
                "trackName": title,
                "artistName": ARTIST,
                "albumName": "Open Horizons",
                "duration": 180.0 + number,
                "instrumental": lyrics is None,
                "plainLyrics": lyrics,
                "syncedLyrics": None,
            }
            records.append(record)
            if title == "Home Again":
                records.append(
                    record
                    | {
                        "id": 9100,
                        "albumName": "Open Horizons (Live)",
                        "duration": 201.0,
                        "plainLyrics": None,
                        "syncedLyrics": "[00:01.00] Leave the bags beside the door\n"
                        "[00:05.50] The kettle knows the way",
                    }
                )
        body = json.dumps(records, indent=1).encode()
        filename = f"lrclib.{number:02d}.json"
        (ROOT / filename).write_bytes(body)
        entries.append(
            {
                "namespace": "lrclib-search",
                "url": search_url(DEFAULT_SERVER, ARTIST, title),
                "file": filename,
                "status": 200,
                "sha256": hashlib.sha256(body).hexdigest(),
            }
        )
    (ROOT / "lrclib.json").write_text(
        json.dumps({"responses": entries}, indent=2) + "\n"
    )


if __name__ == "__main__":
    import sys

    from build_demo_metadata import build as build_metadata

    ROOT.mkdir(parents=True, exist_ok=True)
    build_lyrics()
    if sys.argv[1:] == ["lyrics"]:
        raise SystemExit
    # Small albums first so UI integration can be checked during generation.
    for album in (*ALBUMS[1:], ALBUMS[0]):
        build(album)
        build_metadata(album, ALBUMS.index(album))
