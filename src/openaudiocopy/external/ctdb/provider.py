"""CTDB protocol and caching policy, with no access to audio or drives."""

from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.repair.ctdb.records import (
    MAX_RECOVERY_BYTES,
    RecoveryRecord,
    parse_recovery,
)
from openaudiocopy.core.verification.ctdb.disc import disc_geometry, lookup_toc
from openaudiocopy.core.verification.ctdb.model import CTDBEntry, CTDBSnapshot
from openaudiocopy.core.verification.ctdb.records import (
    MAX_DATABASE_BYTES,
    parse_database,
)
from openaudiocopy.core.verification.lookup import LookupStatus

from ..http import Request, TransportError
from ..resources import FetchMode, ResourceClient

BASE_URL = "https://db.cue.tools"


class CTDBProvider:
    def __init__(self, resources: ResourceClient, base_url: str = BASE_URL) -> None:
        self.resources = resources
        self.base_url = base_url.rstrip("/")

    def recovery(
        self,
        entry: CTDBEntry,
        cancel: CancellationToken,
        mode: FetchMode = FetchMode.ONLINE,
    ) -> RecoveryRecord:
        if not entry.recovery_url:
            raise ValueError("This CTDB entry has no recovery record")
        url = urlsplit(urljoin(self.base_url + "/", entry.recovery_url))
        base = urlsplit(self.base_url)
        if (
            url.scheme not in ("http", "https")
            or url.username is not None
            or url.password is not None
            or url.port not in (None, 443 if url.scheme == "https" else 80)
            or url.fragment
        ):
            raise ValueError("Unexpected CTDB recovery address")
        if url.hostname in ("db.cuetools.net", "db.cue.tools"):
            url = url._replace(scheme="https", netloc="db.cue.tools")
        # Live CTDB responses publish recovery records on this HTTP-only host.
        # Restrict it explicitly; the record must match the HTTPS lookup signature
        # and the repaired stream must satisfy the expected CRC and syndromes.
        official_parity = url.hostname == "p.cuetools.net" and url.scheme in (
            "http",
            "https",
        )
        same_service = url.hostname == base.hostname and url.scheme == "https"
        if not (official_parity or same_service):
            raise ValueError("Unexpected CTDB recovery address")
        request = Request(
            url=urlunsplit(url),
            max_bytes=MAX_RECOVERY_BYTES,
            minimum_interval=1.0,
        )
        resource = self.resources.get(
            "ctdb-recovery-v1",
            request,
            cancel,
            mode=mode,
            validate=lambda data: parse_recovery(data, entry),
        )
        if resource.response.status == 404:
            raise TransportError("CTDB recovery record is unavailable")
        return parse_recovery(resource.response.body, entry)

    def lookup(
        self,
        layout: DiscLayout,
        cancel: CancellationToken,
        mode: FetchMode = FetchMode.ONLINE,
    ) -> CTDBSnapshot:
        """Fetch the records of the disc's audio program.

        Raises ValueError for a disc whose audio CTDB cannot verify.
        """
        disc = disc_geometry(layout)
        query = urlencode(
            {
                "version": 3,
                "ctdb": 1,
                "fuzzy": 0,
                "metadata": "none",
                "toc": lookup_toc(layout),
            }
        )
        request = Request(
            url=f"{self.base_url}/lookup2.php?{query}",
            max_bytes=MAX_DATABASE_BYTES,
            minimum_interval=1.0,
        )
        try:
            resource = self.resources.get(
                "ctdb-verification-v1",
                request,
                cancel,
                mode=mode,
                validate=lambda data: parse_database(data, disc),
            )
            if resource.response.status == 404:
                return CTDBSnapshot(
                    disc,
                    LookupStatus.ABSENT,
                    f"Disc absent from CTDB ({resource.description})",
                )
            database = parse_database(resource.response.body, disc)
            return CTDBSnapshot(
                disc=disc,
                status=LookupStatus.AVAILABLE,
                detail=f"CTDB {resource.description}",
                database=database,
            )
        except TransportError as error:
            return CTDBSnapshot(disc, LookupStatus.UNAVAILABLE, str(error))
        except ValueError as error:
            return CTDBSnapshot(disc, LookupStatus.INVALID, str(error))
