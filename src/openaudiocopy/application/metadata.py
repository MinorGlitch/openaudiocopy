"""Selected-source metadata lookup and explicit native-library persistence."""

from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.external.musicbrainz.provider import MusicBrainzProvider
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.models import (
    LookupResult,
    MetadataCandidate,
    MetadataProvider,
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

    def save(self, record: DiscRecord, cancel: CancellationToken) -> DiscRecord:
        cancel.check()
        library = Library(self.library_path)
        return library.save_metadata(record, cancel)


def metadata_services(
    path: Path, resources: ResourceClient, contact: str
) -> dict[str, MetadataService]:
    """Bind available adapters once; the review workflow does not choose adapters."""
    return {
        "musicbrainz": MetadataService(path, MusicBrainzProvider(resources, contact)),
        "local": MetadataService(path, None),
    }
