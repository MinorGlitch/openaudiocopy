"""Freeze extra provider responses from the existing synthetic album metadata.

Run explicitly after metadata or protocol changes. This reads no audio, accesses
no network and preserves the separate verification fixtures. Production uses only
the resulting files and manifest hashes, including in damaged-disc scenarios.
"""

import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.verification.ctdb.disc import lookup_toc
from openaudiocopy.core.verification.ctdb.records import NAMESPACE as CTDB_NS
from openaudiocopy.demo.catalog import ALBUMS, Album
from openaudiocopy.external.accuraterip.metadata import METADATA_URL
from openaudiocopy.external.accuraterip.metadata_parser import metadata_disc_id
from openaudiocopy.external.gd3.parser import disc_toc
from openaudiocopy.external.gd3.soap import ENDPOINT as GD3_URL
from openaudiocopy.external.gd3.soap import NAMESPACE as GD3_NS
from openaudiocopy.external.gd3.soap import SOAP
from openaudiocopy.external.gnudb.protocol import query_command
from openaudiocopy.external.gnudb.provider import ENDPOINT as GNUDB_URL
from openaudiocopy.external.http import Request

ROOT = Path(__file__).resolve().parents[1] / "src/openaudiocopy/demo/data"
NAMESPACES = {
    "accuraterip-metadata-v1",
    "accuraterip-artwork-v1",
    "ctdb-metadata-v1",
    "ctdb-artwork-v1",
    "gnudb-query",
    "gnudb-record",
    "gd3-metadata",
}


def gd3_key(
    operation: str,
    parameters: tuple[tuple[str, str], ...],
    *,
    eac_subscription: bool = False,
) -> str:
    account = hashlib.sha256(b"virtual").hexdigest()
    selection = hashlib.sha256(repr(parameters).encode()).hexdigest()
    prefix = "gd3-eac" if eac_subscription else "gd3"
    return f"{prefix}:{account}:{operation}:{selection}"


def soap_result(operation: str) -> tuple[ET.Element, ET.Element]:
    root = ET.Element(f"{{{SOAP}}}Envelope")
    header = ET.SubElement(root, f"{{{SOAP}}}Header")
    auth = ET.SubElement(header, f"{{{GD3_NS}}}AuthHeader")
    ET.SubElement(auth, f"{{{GD3_NS}}}RequestID").text = "42"
    body = ET.SubElement(root, f"{{{SOAP}}}Body")
    response = ET.SubElement(body, f"{{{GD3_NS}}}{operation}Response")
    result = ET.SubElement(response, f"{{{GD3_NS}}}{operation}Result")
    return root, result


def gd3_fields(node: ET.Element, values: dict[str, str]) -> None:
    for name, value in values.items():
        ET.SubElement(node, f"{{{GD3_NS}}}{name}").text = value


def build(album: Album, album_index: int) -> None:
    manifest_path = ROOT / f"{album.key}.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["responses"] = [
        row for row in manifest["responses"] if row["namespace"] not in NAMESPACES
    ]
    releases = json.loads((ROOT / f"{album.key}.metadata.json").read_text())["releases"]
    layout = album.layout

    def response(
        namespace: str,
        url: str,
        filename: str,
        data: bytes,
        *,
        cache_key: str | None = None,
        existing: bool = False,
    ) -> None:
        if not existing:
            (ROOT / filename).write_bytes(data)
        row = {
            "namespace": namespace,
            "url": url,
            "file": filename,
            "status": 200,
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        if cache_key is not None:
            row["cache_key"] = cache_key
        manifest["responses"].append(row)

    primary = releases[0]
    artist = primary["artist-credit"][0]["name"]
    tracks = primary["media"][0]["tracks"]
    artwork_url = f"http://meta.accuraterip.com/albumart/{album_index + 1:08x}"
    ar_request = Request(
        METADATA_URL,
        1024 * 1024,
        method="POST",
        body=json.dumps(
            {"accurateripdiscid": metadata_disc_id(layout)}, separators=(",", ":")
        ).encode(),
    )
    ar_data = {
        "Artist": artist,
        "Album": primary["title"],
        "Year": "2026",
        "Genre": "Jazz\rInstrumental",
        "Label": "Example Records",
        "CatalogNum": "OAC-001",
        "_tocid": str(1000 + album_index),
        "_albumid": str(2000 + album_index),
        "_arturl": artwork_url,
        "tracks": [
            {
                "TrackNumber": str(track["position"]),
                "Title": track["title"],
                "Artist": artist,
                "Composers": "Example Composer",
            }
            for track in tracks
        ],
    }
    response(
        "accuraterip-metadata-v1",
        METADATA_URL,
        f"{album.key}.ar-metadata.json",
        json.dumps(ar_data, ensure_ascii=False).encode(),
        cache_key=ar_request.storage_key,
    )
    response(
        "accuraterip-artwork-v1",
        artwork_url,
        f"{album.key}.cover0.png",
        (ROOT / f"{album.key}.cover0.png").read_bytes(),
        existing=True,
    )

    ctdb = ET.Element("ctdb", {"xmlns": CTDB_NS})
    ET.SubElement(ctdb, "entry")
    match_root, matches = soap_result("MatchCDID")
    gnudb_matches = ["210 Found exact matches, list follows"]
    for edition, release in enumerate(releases):
        cover_name = f"{album.key}.cover{edition}.png"
        cover = (ROOT / cover_name).read_bytes()
        cover_url = f"https://coverartarchive.org/release/{release['id']}/1-1200.png"
        title = release["title"]
        node = ET.SubElement(
            ctdb,
            "metadata",
            {
                "source": "musicbrainz",
                "id": release["id"],
                "artist": artist,
                "album": title,
                "year": "2026",
                "genre": "Jazz",
                "discnumber": "1",
                "disccount": "1",
                "discname": release["disambiguation"],
            },
        )
        for track in tracks:
            ET.SubElement(node, "track", {"name": track["title"], "artist": artist})
        ET.SubElement(
            node, "label", {"name": "Example Records", "catno": f"OAC-00{edition + 1}"}
        )
        ET.SubElement(
            node, "release", {"date": release["date"], "country": release["country"]}
        )
        ET.SubElement(node, "coverart", {"uri": cover_url, "primary": "true"})
        response("ctdb-artwork-v1", cover_url, cover_name, cover, existing=True)

        gnucdid = f"{0x10000000 + album_index * 10 + edition:08x}"
        gnudb_matches.append(f"data {gnucdid} {artist} / {title}")
        entry = [
            f"210 data {gnucdid} CD database entry follows",
            "# xmcd",
            "# Track frame offsets:",
            *(f"# {track.start + 150}" for track in layout.tracks),
            "#",
            f"# Disc length: {(layout.lead_out + 150) // 75} seconds",
            f"# Artid: {release['id']}",
            f"DISCID={cddb_id(layout):08x}",
            f"DTITLE={artist} / {title}",
            "DYEAR=2026",
            "DGENRE=Jazz",
        ]
        for index, track in enumerate(layout.tracks):
            title = tracks[index]["title"] if track.kind == TrackKind.AUDIO else "Data"
            entry.append(f"TTITLE{index}={title}")
        entry.extend(("EXTD=" + release["disambiguation"], "PLAYORDER=", ".", ""))
        command = {"cmd": f"cddb read data {gnucdid}", "proto": "6"}
        response(
            "gnudb-record",
            f"{GNUDB_URL}?{urlencode(command)}",
            f"{album.key}.gnudb{edition}.txt",
            "\n".join(entry).encode(),
        )

        album_code = str(100000 + album_index * 10 + edition)
        match = ET.SubElement(matches, f"{{{GD3_NS}}}AlbumCode")
        gd3_fields(
            match,
            {
                "AlbumCode": album_code,
                "MatchType": "1",
                "Artist": artist,
                "Album": release["title"],
                "RequestID": "42",
            },
        )
        detail_root, details = soap_result("RetrieveAlbum")
        gd3_fields(
            details,
            {
                "AlbumCode": album_code,
                "Artist": artist,
                "Album": release["title"],
                "AlbumYear": "2026",
                "Compilation": "false",
                "Genre": "Jazz",
                "Publisher": "Example Records",
                "CatalogNumber": f"OAC-00{edition + 1}",
                "Country": release["country"],
                "AlbumImage": base64.b64encode(cover).decode(),
            },
        )
        collection = ET.SubElement(details, f"{{{GD3_NS}}}trackMeta")
        for track in tracks:
            node = ET.SubElement(collection, f"{{{GD3_NS}}}TrackMeta")
            gd3_fields(
                node,
                {
                    "TrackNumber": str(track["position"]),
                    "TrackName": track["title"],
                    "TrackArtist": artist,
                    "ComposerName": "Example Composer",
                },
            )
        for eac_subscription in (False, True):
            response(
                "gd3-metadata",
                GD3_URL,
                f"{album.key}.gd3-album{edition}.xml",
                ET.tostring(detail_root, encoding="utf-8"),
                cache_key=gd3_key(
                    "RetrieveAlbum",
                    (("AlbumID", album_code), ("LanguageCode", "0")),
                    eac_subscription=eac_subscription,
                ),
            )

    for search in ("default", "fast", "extensive"):
        query = {
            "version": 3,
            "ctdb": 0,
            "fuzzy": 0,
            "metadata": search,
            "toc": lookup_toc(layout),
        }
        response(
            "ctdb-metadata-v1",
            f"https://db.cue.tools/lookup2.php?{urlencode(query)}",
            f"{album.key}.ctdb-metadata.xml",
            ET.tostring(ctdb, encoding="utf-8"),
        )
    gnudb_matches.extend((".", ""))
    query = {"cmd": query_command(layout), "proto": "6"}
    response(
        "gnudb-query",
        f"{GNUDB_URL}?{urlencode(query)}",
        f"{album.key}.gnudb-query.txt",
        "\n".join(gnudb_matches).encode(),
    )
    for eac_subscription in (False, True):
        response(
            "gd3-metadata",
            GD3_URL,
            f"{album.key}.gd3-matches.xml",
            ET.tostring(match_root, encoding="utf-8"),
            cache_key=gd3_key(
                "MatchCDID",
                (("CDID", disc_toc(layout)),),
                eac_subscription=eac_subscription,
            ),
        )
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    for index, album in enumerate(ALBUMS):
        build(album, index)
