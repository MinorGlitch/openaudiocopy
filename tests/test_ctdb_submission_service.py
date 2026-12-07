"""Sending a rip to CTDB: the CUETools client's request sequence and its outcomes.

A scripted transport answers as the public server does. Nothing leaves the
process.
"""

import re

import pytest
from support.http import ScriptedTransport

from openaudiocopy.application.ctdb_submission import (
    CTDBSubmissionService,
    SubmissionPreview,
    SubmissionReview,
    ctdb_drive_name,
    hardware_user_id,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.verification.ctdb.submission import (
    CTDBSignature,
    PlannedSubmission,
    SubmissionRequest,
    SubmissionState,
)
from openaudiocopy.external.ctdb.submission import SUBMIT_URL, CTDBSubmitClient
from openaudiocopy.external.http import Request, Response, TransportError

NAMESPACE = 'xmlns="http://db.cuetools.net/ns/mmd-1.0#"'
READ = CTDBSignature(
    toc="0:20:83",
    crc32=0x12345678,
    track_crcs=(1, 2),
    syndrome=tuple(range(16)),
)
RECOVERY = b"\x01\x02" * 64


def reply(status: str, message: str, npar: int | None = None) -> Response:
    extra = f' npar="{npar}"' if npar is not None else ""
    return Response(
        200,
        f'<ctdb {NAMESPACE} status="{status}" message="{message}"{extra}/>'.encode(),
    )


def request(*planned: PlannedSubmission, quality: int = 100) -> SubmissionRequest:
    return SubmissionRequest(
        disc_id="tocid",
        planned=planned or (PlannedSubmission(READ, 0),),
        newest_entry=9,
        confidence=4,
        quality=quality,
        artist="Artist",
        title="Album",
        recovery=lambda _offset, npar: RECOVERY[: npar * 8],
    )


def service(
    transport: ScriptedTransport, review: SubmissionReview | None = None
) -> CTDBSubmissionService:
    return CTDBSubmissionService(
        CTDBSubmitClient(transport, "PLEXTOR - PX-716A"),
        user_id="user",
        drive_name="PLEXTOR - PX-716A",
        review=review,
    )


def form(sent: Request) -> dict[str, str]:
    pattern = rb'name="([a-z0-9]+)"\r\n\r\n(.*?)\r\n'
    return {
        name.decode(): value.decode() for name, value in re.findall(pattern, sent.body)
    }


def test_a_new_entry_is_posted_once() -> None:
    transport = ScriptedTransport(reply("success", "tocid has been submitted"))

    result = service(transport)(request(), CancellationToken())

    assert (result.state, result.message) == (
        SubmissionState.SENT,
        "tocid has been submitted",
    )
    (sent,) = transport.requests
    assert (sent.url, sent.method) == (SUBMIT_URL, "POST")
    assert sent.user_agent.startswith("OpenAudioCopy ")
    assert sent.user_agent.endswith("(PLEXTOR - PX-716A)")
    values = form(sent)
    assert values["confidence"] == "4" and values["quality"] == "100"
    assert values["artist"] == "Artist" and values["title"] == "Album"
    assert values["userid"] == "user" and "confirmid" not in values


def test_requested_recovery_data_follows_in_a_second_post() -> None:
    answers = [
        reply("parity needed", "parity needed", 8),
        reply("success", "tocid has been uploaded"),
    ]
    transport = ScriptedTransport(lambda _request, _cancel: answers.pop(0))

    result = service(transport)(request(), CancellationToken())

    assert result.state == SubmissionState.SENT
    first, second = transport.requests
    assert b'filename="data.bin"' not in first.body
    assert form(first)["npar"] == "16"
    assert form(second)["npar"] == "8" and form(second)["parityfile"] == "1"
    assert b'filename="data.bin"' in second.body
    assert RECOVERY[:64] in second.body


def test_each_matching_entry_is_confirmed_with_confidence_one() -> None:
    transport = ScriptedTransport(reply("success", "tocid has been confirmed"))
    planned = (
        PlannedSubmission(READ, 0, confirm_entry=3),
        PlannedSubmission(READ, 12, confirm_entry=7),
    )

    result = service(transport)(request(*planned), CancellationToken())

    assert result.message == "tocid has been confirmed, tocid has been confirmed"
    assert [form(sent)["confirmid"] for sent in transport.requests] == ["3", "7"]
    assert {form(sent)["confidence"] for sent in transport.requests} == {"1"}


def test_a_refusal_is_reported_with_the_servers_reason() -> None:
    transport = ScriptedTransport(reply("error", "duplicate submission"))

    result = service(transport)(request(), CancellationToken())

    assert (result.state, result.message) == (
        SubmissionState.REFUSED,
        "duplicate submission",
    )


def test_an_unreachable_server_is_one_failed_attempt() -> None:
    transport = ScriptedTransport(TransportError("Connection refused"))

    result = service(transport)(request(), CancellationToken())

    assert (result.state, result.message) == (
        SubmissionState.FAILED,
        "Connection refused",
    )
    assert len(transport.requests) == 1


def test_a_new_entry_below_ctdbs_minimum_quality_is_not_sent() -> None:
    transport = ScriptedTransport(reply("success", "unused"))

    result = service(transport)(request(quality=49), CancellationToken())

    assert result.state == SubmissionState.SKIPPED
    assert transport.requests == []


def test_a_low_quality_rip_still_confirms_an_entry_it_matches() -> None:
    transport = ScriptedTransport(reply("success", "tocid has been confirmed"))
    planned = PlannedSubmission(READ, 0, confirm_entry=3)

    result = service(transport)(request(planned, quality=10), CancellationToken())

    assert result.state == SubmissionState.SENT


@pytest.mark.parametrize("send", [True, False])
def test_the_review_sees_every_form_before_anything_is_sent(send: bool) -> None:
    transport = ScriptedTransport(reply("success", "tocid has been submitted"))
    previews: list[SubmissionPreview] = []

    def review(preview: SubmissionPreview, _cancel: CancellationToken) -> bool:
        assert transport.requests == []
        previews.append(preview)
        return send

    result = service(transport, review)(request(), CancellationToken())

    (preview,) = previews
    assert dict(preview.forms[0])["toc"] == "0:20:83"
    assert preview.recovery_bytes == 376320
    if send:
        assert result.state == SubmissionState.SENT
    else:
        assert result.state == SubmissionState.DECLINED
        assert transport.requests == []


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("PLEXTOR DVDR   PX-716A", "PLEXTOR - DVDR PX-716A"),
        ("TSSTcorp CDDVDW SH-222BB", "TSSTcorp - CDDVDW SH-222BB"),
        ("Virtual", "Virtual"),
    ],
)
def test_drive_names_take_ctdbs_vendor_separator(model: str, expected: str) -> None:
    assert ctdb_drive_name(model) == expected


def test_the_user_id_is_a_stable_hash() -> None:
    first, second = hardware_user_id(), hardware_user_id()

    assert first == second
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", first)
