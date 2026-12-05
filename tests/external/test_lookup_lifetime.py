"""Independent regressions for lookup lifetime and audio/result state boundaries."""

import socket
import threading
import time
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.scripted_drive import CachedBackend

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import SampleFrameCount, SectorAddress
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.core.verification.accuraterip.snapshot import (
    AccurateRipSnapshot,
    LookupStatus,
)
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import (
    HttpxTransport,
    Request,
    Response,
    TransportError,
)
from openaudiocopy.external.resources import ResourceClient
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.drive_offset import DriveOffsetDialog


@pytest.mark.parametrize("cancel_request", [False, True])
def test_slow_system_dns_cannot_hold_request_past_cancel_or_deadline(
    monkeypatch: pytest.MonkeyPatch,
    cancel_request: bool,
) -> None:
    entered = threading.Event()
    completed = threading.Event()
    release = threading.Event()
    resolver = socket.getaddrinfo

    def slow_resolve(
        host: str | bytes | None,
        port: str | int | None,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[
        tuple[
            socket.AddressFamily,
            socket.SocketKind,
            int,
            str,
            tuple[int, bytes] | tuple[str, int] | tuple[str, int, int, int],
        ]
    ]:
        entered.set()
        release.wait(5)
        try:
            return resolver(host, port, family, type, proto, flags)
        finally:
            completed.set()

    monkeypatch.setattr(socket, "getaddrinfo", slow_resolve)
    cancel = CancellationToken()

    def cancel_after_start() -> None:
        if entered.wait(2):
            cancel.cancel()

    canceller = None
    if cancel_request:
        canceller = threading.Thread(target=cancel_after_start, daemon=True)
        canceller.start()

    # Give cancellation its own deadline so TLS/client setup cannot make the
    # request timeout win before the cancellation thread observes DNS entry.
    timeout = 5.0 if cancel_request else 1.0
    started = time.monotonic()
    try:
        expected = JobCancelled if cancel_request else TransportError
        with pytest.raises(expected):
            HttpxTransport().send(
                Request("http://localhost:1/", max_bytes=100, timeout=timeout),
                cancel,
            )
        assert entered.is_set()
        assert not completed.is_set()
        assert time.monotonic() - started < 2
    finally:
        release.set()
        if canceller is not None:
            canceller.join(timeout=2)
        assert completed.wait(2)


@pytest.mark.parametrize("lookup", [LookupStatus.ABSENT, LookupStatus.UNAVAILABLE])
def test_incomplete_checksum_window_keeps_audio_state_when_lookup_unavailable(
    lookup: LookupStatus,
) -> None:
    track = DiscTrack(1, SectorAddress(0), SectorAddress(20))
    layout = DiscLayout("missing-audio", (track,), SectorAddress(20))
    verifier = AccurateRipVerifier(
        layout,
        None,
        enabled=True,
        snapshot=AccurateRipSnapshot(disc_id(layout), lookup, "lookup detail"),
    )
    checksum = verifier.accumulator(track, SampleFrameCount(20 * 588))
    assert checksum is not None
    checksum.update(bytes(20 * 2352), observed=False)
    result = verifier.verify(track, checksum.digest())
    assert result.status == VerificationStatus.INCOMPLETE
    assert "lookup detail" in result.detail


class WaitingTransport:
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.closed = threading.Event()

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        self.entered.set()
        try:
            cancel.wait(10)
            return Response(404, b"")
        finally:
            self.closed.set()


def test_main_window_close_cancels_offset_lookup_before_destroying_worker(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    window.show()
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    transport = WaitingTransport()
    service = AccurateRipProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "responses.sqlite3"))
    )
    dialog = DriveOffsetDialog(
        drive.identity,
        drive.info.name,
        drive,
        window.controller.drive_offsets,
        service,
        window,
    )
    window.show_dialog(dialog)
    dialog.lookup()
    qtbot.waitUntil(transport.entered.is_set)

    assert dialog.busy
    window.close()
    assert window.isVisible()
    qtbot.waitUntil(lambda: not window.isVisible())
    assert transport.closed.is_set()
    assert window.controller.drive_offsets.load(drive.identity) is None


def test_saturated_dns_fails_without_new_workers_and_late_answer_is_discarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.external import dns

    release = threading.Event()
    completed = threading.Event()
    resolver = socket.getaddrinfo
    calls = []

    def blocked_resolve(
        host: str | bytes | None,
        port: str | bytes | int | None,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[dns.AddressInfo]:
        calls.append(host)
        try:
            assert release.wait(3)
            return resolver(host, port, family, type, proto, flags)
        finally:
            completed.set()

    monkeypatch.setattr(dns, "_resolver", dns.Resolver(limit=1))
    monkeypatch.setattr(socket, "getaddrinfo", blocked_resolve)
    request = Request("http://localhost:1/", max_bytes=100, timeout=0.15)
    try:
        with pytest.raises(TransportError):
            HttpxTransport().send(request, CancellationToken())
        assert len(calls) == 1
        started = time.monotonic()
        with pytest.raises(TransportError, match="DNS resolution capacity"):
            HttpxTransport().send(request, CancellationToken())
        assert time.monotonic() - started < 0.5
        assert len(calls) == 1
    finally:
        release.set()
        assert completed.wait(2)
