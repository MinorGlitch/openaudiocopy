"""Provider failures, cache policy and extraction integration without live services."""

import json
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.offsets import lookup_offset
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import SampleFrameOffset, SectorAddress
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.disc import AccurateRipDiscId, disc_id
from openaudiocopy.core.verification.accuraterip.snapshot import LookupStatus
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.external.accuraterip.offsets import find_offset, parse_offsets
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import Request, Response, TransportError
from openaudiocopy.external.resources import FetchMode, ResourceClient

DISC = AccurateRipDiscId(2, 1, 2, 3)
BODY = struct.pack("<BIII", 2, 1, 2, 3) + struct.pack("<BII", 9, 123, 456) * 2


class Transport:
    def __init__(self, response: Response | Exception) -> None:
        self.response = response
        self.requests: list[Request] = []

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def provider(tmp_path: Path, transport: Transport) -> AccurateRipProvider:
    return AccurateRipProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite3"))
    )


def offset_bytes(offset: int, name: str = "ACME - CDROM", confidence: int = 9) -> bytes:
    return (
        struct.pack("<h", offset)
        + name.encode().ljust(33, b"\0")
        + bytes((confidence,))
        + bytes(33)
    )


@pytest.mark.parametrize(
    ("response", "status"),
    [
        (Response(200, BODY), LookupStatus.AVAILABLE),
        (Response(404, b""), LookupStatus.ABSENT),
        (Response(503, b""), LookupStatus.UNAVAILABLE),
        (Response(403, b""), LookupStatus.UNAVAILABLE),
        (TransportError("timeout"), LookupStatus.UNAVAILABLE),
        (Response(200, b""), LookupStatus.INVALID),
        (Response(200, BODY[:-1]), LookupStatus.INVALID),
        (
            Response(200, BODY.replace(struct.pack("<I", 1), struct.pack("<I", 10), 1)),
            LookupStatus.INVALID,
        ),
    ],
)
def test_statuses_are_distinct(
    tmp_path: Path, response: Response | Exception, status: LookupStatus
) -> None:
    transport = Transport(response)
    assert (
        provider(tmp_path, transport).lookup(DISC, CancellationToken()).status == status
    )
    assert transport.requests[0].url.endswith("/1/0/0/" + DISC.filename)


def test_offline_expiry_refresh_and_invalid_response_keeps_good_cache(
    tmp_path: Path,
) -> None:
    transport = Transport(Response(200, BODY))
    now = [100.0]
    client = ResourceClient(
        transport, ResponseCache(tmp_path / "cache.sqlite3"), lambda: now[0]
    )
    service = AccurateRipProvider(client)
    assert service.lookup(DISC, CancellationToken()).status == LookupStatus.AVAILABLE
    now[0] += 86401
    transport.response = TransportError("offline")
    offline = service.lookup(DISC, CancellationToken(), FetchMode.OFFLINE)
    assert offline.status == LookupStatus.AVAILABLE and "expired" in offline.detail
    assert len(transport.requests) == 1
    assert service.lookup(DISC, CancellationToken()).status == LookupStatus.UNAVAILABLE
    transport.response = Response(200, b"bad")
    assert (
        service.lookup(DISC, CancellationToken(), FetchMode.REFRESH).status
        == LookupStatus.INVALID
    )
    assert (
        service.lookup(DISC, CancellationToken(), FetchMode.OFFLINE).database
        == offline.database
    )
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        service.lookup(DISC, cancel, FetchMode.OFFLINE)


def test_absence_cache_expires_and_does_not_cross_namespaces(tmp_path: Path) -> None:
    transport = Transport(Response(404, b""))
    now = [100.0]
    service = AccurateRipProvider(
        ResourceClient(
            transport, ResponseCache(tmp_path / "cache.sqlite3"), lambda: now[0]
        )
    )
    assert service.lookup(DISC, CancellationToken()).status == LookupStatus.ABSENT
    transport.response = Response(200, BODY)
    assert service.lookup(DISC, CancellationToken()).status == LookupStatus.ABSENT
    now[0] += 3601
    assert service.lookup(DISC, CancellationToken()).status == LookupStatus.AVAILABLE
    missing = replace(DISC, cddb=4)
    assert (
        service.lookup(missing, CancellationToken(), FetchMode.OFFLINE).status
        == LookupStatus.UNAVAILABLE
    )
    assert (
        service.drive_offset(
            "ACME CDROM", CancellationToken(), FetchMode.OFFLINE
        ).status
        == LookupStatus.UNAVAILABLE
    )


def test_drive_names_conflicts_and_lookup_source_locations(tmp_path: Path) -> None:
    parsed = parse_offsets(offset_bytes(-6))
    assert find_offset(parsed, "ACME CDROM") == parsed[0]
    assert find_offset(parsed, "ACME CDROM PLUS") is None
    with pytest.raises(ValueError, match="Conflicting"):
        find_offset(parse_offsets(offset_bytes(-6) + offset_bytes(48)), "ACME CDROM")
    with pytest.raises(ValueError):
        parse_offsets(offset_bytes(-6)[:-1])
    identity = HardwareIdentity("drive", "ACME CDROM", "1.0", "test", "test")
    transport = Transport(Response(200, offset_bytes(-6)))
    service = provider(tmp_path, transport)
    record = lookup_offset(
        DriveOffset(identity), service, CancellationToken(), FetchMode.REFRESH
    ).record
    assert record.frames == -6 and record.origin == OffsetOrigin.PUBLISHED
    assert record.published_sha256 is not None
    transport.response = Response(200, offset_bytes(48))
    assert (
        lookup_offset(
            record, service, CancellationToken(), FetchMode.REFRESH
        ).record.frames
        == 48
    )
    manual = replace(record, frames=99, origin=OffsetOrigin.MANUAL)
    assert (
        lookup_offset(
            manual, service, CancellationToken(), FetchMode.REFRESH
        ).record.frames
        == 99
    )


@pytest.mark.parametrize("correction", [-589, -1, 0, 1, 589])
@pytest.mark.parametrize("chunk", [1, 7, 32])
def test_online_snapshot_reaches_exact_pcm_extraction(
    tmp_path: Path, correction: int, chunk: int
) -> None:
    reference = json.loads(
        (Path(__file__).parents[1] / "fixtures/accuraterip/extraction.json").read_text()
    )["discs"][0]
    response = bytes.fromhex(reference["response_hex"])

    def pcm(start: int, end: int) -> bytes:
        return b"".join(
            struct.pack("<I", ((0x9E3779B9 * (i + 1)) ^ 0x5A5A5A5A) & 0xFFFFFFFF)
            for i in range(start, end)
        )

    from openaudiocopy.core.models.units import SectorCount

    layout = DiscLayout(
        "disc",
        tuple(
            DiscTrack(i + 1, SectorAddress(i * 24), SectorAddress((i + 1) * 24))
            for i in range(3)
        ),
        SectorAddress(72),
    )
    drive = VirtualDrive(layout, MemoryPcm(pcm(-correction, 72 * 588 - correction)))
    transport = Transport(Response(200, response))
    plan = make_plan(
        drive.info,
        layout,
        [2],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(chunk),
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
    )
    result = extract(
        plan,
        drive,
        CancellationToken(),
        lambda event: None,
        provider(tmp_path, transport),
        FetchMode.ONLINE,
    )
    assert result.phase == JobPhase.COMPLETED
    track = result.tracks[0]
    assert track.accuraterip.status == VerificationStatus.VERIFIED
    assert track.accuraterip.disc_id == disc_id(layout).filename
    assert track.output is not None
    with wave.open(str(track.output)) as audio:
        assert audio.readframes(audio.getnframes()) == pcm(24 * 588, 48 * 588)
    assert len(transport.requests) == 1


def test_lookup_cancellation_creates_no_output(tmp_path: Path) -> None:
    from openaudiocopy.devices.virtual import demonstration_drive

    drive = demonstration_drive()
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    cancel = CancellationToken()
    cancel.cancel()
    transport = Transport(Response(404, b""))
    result = extract(
        plan,
        drive,
        cancel,
        lambda event: None,
        provider(tmp_path, transport),
        FetchMode.ONLINE,
    )
    assert result.phase == JobPhase.CANCELLED and result.directory is None
    assert not transport.requests
