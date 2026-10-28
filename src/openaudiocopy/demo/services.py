"""Closed synthetic service transport with the normal provider/cache contracts."""

import hashlib
import json
import time
from importlib.resources import files

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.cache import CachedResponse, ResponseCache
from openaudiocopy.external.http import Request, Response, TransportError
from openaudiocopy.external.resources import ResourceClient

from .catalog import Album, Scenario


class DemoTransport:
    """Unknown URLs fail closed: synthetic IDs must never reach public services."""

    def __init__(self, responses: dict[str, Response]) -> None:
        self.responses = responses

    def get(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        cancel.wait(0.15)
        response = self.responses.get(request.url)
        if response is None:
            raise TransportError("No bundled response for this virtual disc request")
        if len(response.body) > request.max_bytes:
            raise TransportError("Virtual service response exceeds request limit")
        return response


def resources(album: Album, scenario: Scenario, cache: ResponseCache) -> ResourceClient:
    root = files("openaudiocopy.demo").joinpath("data")
    manifest = json.loads(root.joinpath(f"{album.key}.json").read_text())
    responses = {}
    verification = {"accuraterip-disc-v1", "ctdb-verification-v1"}
    for item in manifest["responses"]:
        body = root.joinpath(item["file"]).read_bytes()
        if hashlib.sha256(body).hexdigest() != item["sha256"]:
            raise ValueError("Bundled virtual disc data failed its integrity check")
        status = item["status"]
        if item["namespace"] in verification:
            if scenario == Scenario.ABSENT:
                status, body = 404, b""
            elif scenario == Scenario.UNAVAILABLE:
                status, body = 503, b""
        response = Response(status, body)
        responses[item["url"]] = response
        if status in (200, 404):
            cache.save(
                item["namespace"], item["url"], CachedResponse(response, time.time())
            )
    return ResourceClient(DemoTransport(responses), cache)
