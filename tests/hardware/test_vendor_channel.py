"""The root helper for vendor commands accepts only reads, and the client maps its
answers to drive errors. pkexec and the drive are replaced by fakes."""

import base64
import io
import json
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware.linux import vendor_channel, vendor_helper
from openaudiocopy.devices.hardware.linux.discovery import LinuxDevice
from openaudiocopy.devices.hardware.linux.vendor_channel import VendorChannel

DEVICE = LinuxDevice("linux:sr0", "Reader", "/dev/sr0", 11, 0, Path("/sys/sr0"))
D8 = bytes.fromhex("D8 00 00 00 00 4B 00 00 00 01 00 00")


@pytest.mark.parametrize(
    "cdb",
    [
        bytes.fromhex("BE 04 00 00 00 00 00 00 01 10 00 00"),
        bytes.fromhex("D8 00 00 00 00 00 00 00 01 00"),
        bytes.fromhex("2A 00 00 00 00 00 00 00 01 00"),
        b"",
    ],
)
def test_the_helper_refuses_everything_but_vendor_reads(cdb: bytes) -> None:
    with pytest.raises(PermissionError):
        vendor_helper.check(cdb, 2352)


def test_the_helper_bounds_the_transfer() -> None:
    vendor_helper.check(D8, 2352)
    with pytest.raises(PermissionError):
        vendor_helper.check(D8, 65 * 2352)


def test_the_helper_answers_each_request_line(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[bytes, int]] = []

    def send(fd: int, cdb: bytes, capacity: int) -> dict[str, object]:
        sent.append((cdb, capacity))
        return {"status": 0, "data": base64.b64encode(b"a" * capacity).decode()}

    monkeypatch.setattr(vendor_helper, "send", send)
    requests = [
        json.dumps({"cdb": base64.b64encode(D8).decode(), "capacity": 2352}),
        json.dumps({"cdb": base64.b64encode(b"\xbe" * 12).decode(), "capacity": 96}),
    ]
    replies = io.StringIO()

    vendor_helper.serve(lambda: 3, requests, replies, closer=lambda _fd: None)

    first, second = (json.loads(line) for line in replies.getvalue().splitlines())
    assert sent == [(D8, 2352)]
    assert base64.b64decode(first["data"]) == b"a" * 2352
    assert "error" in second


class FakeHelper:
    def __init__(self, lines: list[str], code: int = 0) -> None:
        self.stdin = io.StringIO()
        self.stdout = io.StringIO("".join(line + "\n" for line in lines))
        self.code = code
        self.killed = False

    def poll(self) -> int | None:
        return None

    def wait(self, timeout: float | None = None) -> int:
        return self.code

    def kill(self) -> None:
        self.killed = True


def channel(helper: FakeHelper, launches: list[list[str]]) -> VendorChannel:
    def launch(arguments: list[str]) -> FakeHelper:
        launches.append(arguments)
        return helper

    return VendorChannel(DEVICE, launcher=launch)


@pytest.fixture(autouse=True)
def pkexec(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vendor_channel.shutil, "which", lambda _name: "/bin/pkexec")


def test_the_helper_starts_once_and_returns_the_audio() -> None:
    audio = base64.b64encode(b"x" * 2352).decode()
    helper = FakeHelper(
        [
            json.dumps({"ready": True}),
            json.dumps({"status": 0, "data": audio}),
            json.dumps({"status": 0, "data": audio}),
        ]
    )
    launches: list[list[str]] = []
    reader = channel(helper, launches)

    assert reader.command(D8, 2352, CancellationToken()) == b"x" * 2352
    assert reader.command(D8, 2352, CancellationToken()) == b"x" * 2352
    (arguments,) = launches
    assert arguments[0] == "/bin/pkexec"
    assert arguments[3:] == [str(vendor_channel.HELPER), "/dev/sr0", "11", "0"]


def test_a_packaged_program_runs_its_bundled_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(vendor_channel.sys, "frozen", True, raising=False)
    monkeypatch.setattr(vendor_channel.sys, "executable", "/opt/oac/openaudiocopy")
    monkeypatch.delenv("APPIMAGE", raising=False)

    assert vendor_channel.helper_arguments(DEVICE) == [
        "/bin/pkexec",
        "/opt/oac/openaudiocopy",
        vendor_channel.FROZEN_HELPER_OPTION,
        "/dev/sr0",
        "11",
        "0",
    ]

    # Inside an AppImage the executable lives in a mount only this user sees.
    monkeypatch.setenv("APPIMAGE", "/home/user/OpenAudioCopy.AppImage")
    arguments = vendor_channel.helper_arguments(DEVICE)
    assert arguments[1] == "/home/user/OpenAudioCopy.AppImage"


def test_a_dismissed_password_prompt_is_a_permission_error() -> None:
    reader = channel(FakeHelper([], code=126), [])

    with pytest.raises(DeviceError) as caught:
        reader.command(D8, 2352, CancellationToken())
    assert caught.value.code == DeviceErrorCode.PERMISSION_DENIED
    assert str(caught.value) == vendor_channel.NOT_GRANTED


def test_a_refused_command_keeps_its_scsi_sense() -> None:
    sense = bytes([0x70, 0, 5, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x20, 0])
    helper = FakeHelper(
        [
            json.dumps({"ready": True}),
            json.dumps({"status": 2, "sense": base64.b64encode(sense).decode()}),
        ]
    )

    with pytest.raises(DeviceError) as caught:
        channel(helper, []).command(D8, 2352, CancellationToken())
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED
    assert str(caught.value) == "SCSI sense 05/20/00"


def test_sessions_share_one_helper_so_the_password_is_asked_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audio = base64.b64encode(b"x" * 2352).decode()
    helper = FakeHelper(
        [json.dumps({"ready": True})] + [json.dumps({"status": 0, "data": audio})] * 2
    )
    launches: list[list[str]] = []

    def launch(arguments: list[str]) -> FakeHelper:
        launches.append(arguments)
        return helper

    monkeypatch.setattr(vendor_channel, "_launch", launch)
    monkeypatch.setattr(vendor_channel, "_shared", {})
    device = replace(DEVICE, major=11, minor=7)

    first = vendor_channel.shared_channel(device)
    first.command(D8, 2352, CancellationToken())
    second = vendor_channel.shared_channel(device)
    second.command(D8, 2352, CancellationToken())

    assert first is second
    assert len(launches) == 1
