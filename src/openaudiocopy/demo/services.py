"""Closed synthetic service transport with the normal provider/cache interfaces."""

import hashlib
import json
import re
import time
from importlib.resources import files

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.verification.ctdb.disc import response_geometry
from openaudiocopy.external.cache import CachedResponse, ResponseCache
from openaudiocopy.external.ctdb.submission import SUBMIT_URL as CTDB_SUBMIT_URL
from openaudiocopy.external.gnudb.submission import SUBMIT_ENDPOINT
from openaudiocopy.external.http import Request, Response, TransportError
from openaudiocopy.external.resources import ResourceClient

from .catalog import ALBUMS, Album, Scenario

# Frozen AccurateRip answers that differ from the clean disc's, by scenario.
ACCURATERIP_VARIANTS = {
    Scenario.ACCURATERIP_UNCONFIRMED: "unconfirmed",
    Scenario.ACCURATERIP_MISMATCH: "mismatch",
}


class DemoTransport:
    """Unknown URLs fail closed: synthetic IDs must never reach public services.

    A GNUDB or CTDB submission gets the service's acceptance and is kept in
    `submissions`, so the virtual workspace shows what a real disc would send.
    """

    def __init__(self, responses: dict[str, Response]) -> None:
        self.responses = responses
        self.submissions: list[Request] = []

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        cancel.wait(0.15)
        if request.method == "POST" and request.url == SUBMIT_ENDPOINT:
            self.submissions.append(request)
            root = files("openaudiocopy.demo").joinpath("data")
            return Response(200, root.joinpath("gnudb-submit.txt").read_bytes())
        if request.method == "POST" and request.url == CTDB_SUBMIT_URL:
            self.submissions.append(request)
            return Response(200, ctdb_acceptance(request.body))
        response = self.responses.get(request.storage_key)
        if response is None:
            raise TransportError("No bundled response for this virtual disc request")
        if len(response.body) > request.max_bytes:
            raise TransportError("Virtual service response exceeds request limit")
        return response


def ctdb_acceptance(body: bytes) -> bytes:
    """CTDB's answer to a submission: confirmed, uploaded or submitted."""
    toc = re.search(rb'name="toc"\r\n\r\n([-0-9:]+)\r\n', body)
    disc_id = response_geometry(toc.group(1).decode()).identifier if toc else ""
    if b'name="confirmid"' in body:
        outcome = "confirmed"
    elif b'name="parityfile"; filename=' in body:
        outcome = "uploaded"
    else:
        outcome = "submitted"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ctdb xmlns="http://db.cuetools.net/ns/mmd-1.0#" status="success" '
        f'message="{disc_id} has been {outcome}"/>'
    ).encode()


def resources(album: Album, scenario: Scenario, cache: ResponseCache) -> ResourceClient:
    root = files("openaudiocopy.demo").joinpath("data")
    # A test CD is known to no service.
    manifest = (
        json.loads(root.joinpath(f"{album.key}.json").read_text())
        if album.offset_test_shift is None
        else {"responses": []}
    )
    responses = {}
    verification = {"accuraterip-disc-v1", "ctdb-verification-v1"}
    items = []
    # Saved-library queries may refer to any bundled album, not just the inserted
    # disc. Keep their requests on this closed transport and frozen responses.
    for saved_album in ALBUMS:
        if saved_album.key == album.key:
            continue
        saved = json.loads(root.joinpath(f"{saved_album.key}.json").read_text())
        items.extend(
            item for item in saved["responses"] if item["namespace"] not in verification
        )
    # Lyrics searches name a title and artist, not a disc, so every album
    # shares the frozen LRCLIB answers.
    items.extend(json.loads(root.joinpath("lrclib.json").read_text())["responses"])
    # Some demo editions share an audio TOC. Preserve the active album's frozen
    # answer when their request keys overlap, as before library-wide lookup.
    items.extend(manifest["responses"])
    cached: list[tuple[str, str, CachedResponse]] = []
    now = time.time()
    for item in items:
        body = root.joinpath(item["file"]).read_bytes()
        if hashlib.sha256(body).hexdigest() != item["sha256"]:
            raise ValueError("Bundled virtual disc data failed its integrity check")
        status = item["status"]
        if item["namespace"] in verification:
            if scenario == Scenario.ABSENT:
                status, body = 404, b""
            elif scenario == Scenario.UNAVAILABLE:
                status, body = 503, b""
        variant = ACCURATERIP_VARIANTS.get(scenario)
        if variant is not None and item["namespace"] == "accuraterip-disc-v1":
            frozen = json.loads(root.joinpath("accuraterip-variants.json").read_text())
            entry = frozen[album.key][variant]
            body = root.joinpath(entry["file"]).read_bytes()
            if hashlib.sha256(body).hexdigest() != entry["sha256"]:
                raise ValueError("Bundled AccurateRip data failed its integrity check")
        if (
            scenario == Scenario.OTHER_PRESSING
            and item["namespace"] == "accuraterip-disc-v1"
        ):
            pressing = json.loads(root.joinpath("pressings.json").read_text())[
                album.key
            ]
            body = root.joinpath(pressing["file"]).read_bytes()
            if hashlib.sha256(body).hexdigest() != pressing["sha256"]:
                raise ValueError("Bundled pressing data failed its integrity check")
        response = Response(status, body)
        key = item.get("cache_key", item["url"])
        responses[key] = response
        if status in (200, 404):
            cached.append((item["namespace"], key, CachedResponse(response, now)))
    # One transaction for the whole disc: a commit per response took most of a
    # second per disc on Windows, where each commit flushes to disk.
    cache.save_many(cached)
    return ResourceClient(DemoTransport(responses), cache)
