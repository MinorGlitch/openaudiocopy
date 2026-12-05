"""Selected-source metadata lookup and explicit native-library persistence."""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.external.accuraterip.metadata import AccurateRipMetadataProvider
from openaudiocopy.external.ctdb.metadata import CTDBMetadataProvider
from openaudiocopy.external.gd3.provider import GD3Provider
from openaudiocopy.external.gd3.soap import GD3Credentials
from openaudiocopy.external.gnudb.provider import GnuDbProvider
from openaudiocopy.external.musicbrainz.provider import MusicBrainzProvider
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.models import (
    LookupResult,
    MetadataCandidate,
    MetadataDetailProvider,
    MetadataProvider,
    MetadataSubmitter,
    SubmissionReceipt,
)


class MetadataService:
    def __init__(self, library_path: Path, provider: MetadataProvider | None) -> None:
        self.library_path, self.provider = library_path, provider

    def lookup(
        self,
        layout: DiscLayout,
        current: DiscRecord,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
    ) -> LookupResult:
        cancel.check()
        if self.provider is None and current.toc_hash:
            records = Library(self.library_path).find_by_toc(current.toc_hash)
            cancel.check()
            if records:
                candidates = tuple(
                    MetadataCandidate(
                        record=record,
                        source="Local library",
                        description="Saved metadata",
                        release_id=next(
                            (
                                i.value
                                for i in record.identifiers
                                if i.scheme == "musicbrainz-release"
                            ),
                            "",
                        ),
                        medium=record.metadata.disc_number or 1,
                        library_id=record.identifier,
                    )
                    for record in records
                )
                return LookupResult(candidates, "Local library; no network request")
        if self.provider is None:
            return LookupResult((), "No saved CD information")
        return self.provider.lookup(layout, cancel, mode=mode)

    def details(
        self,
        candidate: MetadataCandidate,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
    ) -> MetadataCandidate:
        cancel.check()
        if not candidate.requires_details:
            return candidate
        if not isinstance(self.provider, MetadataDetailProvider):
            raise ValueError("This provider cannot retrieve release details")
        return self.provider.details(candidate, cancel, mode=mode)

    @property
    def submits(self) -> bool:
        return isinstance(self.provider, MetadataSubmitter)

    def check_submission(
        self, record: DiscRecord, *, placeholders: frozenset[str] = frozenset()
    ) -> None:
        """Refuse CD information the provider would not take, before asking."""
        if not isinstance(self.provider, MetadataSubmitter):
            raise ValueError("This provider does not take CD information")
        self.provider.check(record, placeholders=placeholders)

    def submit(
        self,
        layout: DiscLayout,
        record: DiscRecord,
        cancel: CancellationToken,
        *,
        placeholders: frozenset[str] = frozenset(),
    ) -> SubmissionReceipt:
        """Send the CD information to the provider, which checks it first."""
        cancel.check()
        if not isinstance(self.provider, MetadataSubmitter):
            raise ValueError("This provider does not take CD information")
        return self.provider.submit(layout, record, cancel, placeholders=placeholders)

    def save(self, record: DiscRecord, cancel: CancellationToken) -> DiscRecord:
        cancel.check()
        library = Library(self.library_path)
        return library.save_metadata(record, cancel)


@dataclass(frozen=True, slots=True)
class ProviderSettings:
    musicbrainz_contact: str = ""
    gnudb_email: str = ""
    ctdb_search: str = "default"
    gd3_eac_subscription: bool = False


def metadata_services(
    path: Path,
    resources: ResourceClient,
    settings: ProviderSettings,
    *,
    gd3_credentials: GD3Credentials | None = None,
) -> dict[str, MetadataService]:
    """Bind available adapters once; the review workflow does not choose adapters."""
    return {
        "musicbrainz": MetadataService(
            path, MusicBrainzProvider(resources, settings.musicbrainz_contact)
        ),
        "local": MetadataService(path, None),
        "accuraterip": MetadataService(path, AccurateRipMetadataProvider(resources)),
        "ctdb": MetadataService(
            path, CTDBMetadataProvider(resources, settings.ctdb_search)
        ),
        "freedb": MetadataService(path, GnuDbProvider(resources, settings.gnudb_email)),
        "gd3": MetadataService(
            path,
            GD3Provider(
                resources,
                gd3_credentials,
                eac_subscription=settings.gd3_eac_subscription,
            ),
        ),
    }
