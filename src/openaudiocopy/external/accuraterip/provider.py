"""AccurateRip service adapter. Only validated native records leave this module."""

import hashlib
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.verification.accuraterip.disc import AccurateRipDiscId
from openaudiocopy.core.verification.accuraterip.records import (
    MAX_DATABASE_BYTES,
    AccurateRipDatabase,
    parse_database,
)
from openaudiocopy.core.verification.accuraterip.snapshot import (
    AccurateRipSnapshot,
    LookupStatus,
)

from ..http import Request, TransportError
from ..resources import FetchMode, ResourceClient
from .offsets import MAX_OFFSET_BYTES, PublishedOffset, find_offset, parse_offsets

BASE_URL = "https://www.accuraterip.com/accuraterip"


@dataclass(frozen=True, slots=True)
class OffsetLookup:
    status: LookupStatus
    detail: str
    offset: PublishedOffset | None = None
    source_sha256: str | None = None


def _disc_response(data: bytes, disc: AccurateRipDiscId) -> AccurateRipDatabase:
    database = parse_database(data, disc)
    if database.matching_blocks == 0:
        raise ValueError("Response contains no records for the requested disc")
    return database


class AccurateRipProvider:
    def __init__(self, resources: ResourceClient, base_url: str = BASE_URL) -> None:
        self.resources = resources
        self.base_url = base_url.rstrip("/")

    def lookup(
        self,
        disc: AccurateRipDiscId,
        cancel: CancellationToken,
        mode: FetchMode = FetchMode.ONLINE,
    ) -> AccurateRipSnapshot:
        try:
            resource = self.resources.get(
                "accuraterip-disc-v1",
                Request(f"{self.base_url}/{disc.relative_path}", MAX_DATABASE_BYTES),
                cancel,
                mode=mode,
                validate=lambda data: _disc_response(data, disc),
            )
            if resource.response.status == 404:
                return AccurateRipSnapshot(
                    disc,
                    LookupStatus.ABSENT,
                    f"Disc absent from AccurateRip ({resource.description})",
                )
            return AccurateRipSnapshot(
                disc,
                LookupStatus.AVAILABLE,
                f"AccurateRip {resource.description}",
                _disc_response(resource.response.body, disc),
            )
        except TransportError as error:
            return AccurateRipSnapshot(disc, LookupStatus.UNAVAILABLE, str(error))
        except ValueError as error:
            return AccurateRipSnapshot(disc, LookupStatus.INVALID, str(error))

    def drive_offset(
        self,
        model: str,
        cancel: CancellationToken,
        mode: FetchMode = FetchMode.ONLINE,
    ) -> OffsetLookup:
        try:
            resource = self.resources.get(
                "accuraterip-drives-v1",
                Request(f"{self.base_url}/DriveOffsets.bin", MAX_OFFSET_BYTES),
                cancel,
                mode=mode,
                validate=parse_offsets,
                ttl=7 * 86400,
            )
            if resource.response.status == 404:
                return OffsetLookup(
                    LookupStatus.UNAVAILABLE, "Drive database unavailable"
                )
            body = resource.response.body
            offset = find_offset(parse_offsets(body), model)
            if offset is None:
                return OffsetLookup(
                    LookupStatus.ABSENT,
                    "No confirmed offset for this exact drive model",
                )
            return OffsetLookup(
                LookupStatus.AVAILABLE,
                f"Published offset ({resource.description}); "
                "not measured on this drive",
                offset,
                hashlib.sha256(body).hexdigest(),
            )
        except TransportError as error:
            return OffsetLookup(LookupStatus.UNAVAILABLE, str(error))
        except ValueError as error:
            return OffsetLookup(LookupStatus.INVALID, str(error))
