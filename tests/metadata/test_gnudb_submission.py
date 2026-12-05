"""GNUDB submissions: EAC's checks, the xmcd record and when it is sent."""

from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from support.http import ScriptedTransport

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.external.gnudb.parser import read_entry
from openaudiocopy.external.gnudb.protocol import Match
from openaudiocopy.external.gnudb.provider import GnuDbProvider
from openaudiocopy.external.gnudb.submission import (
    MAX_LINE_CHARS,
    SUBMIT_ENDPOINT,
    check_record,
    entry_text,
)
from openaudiocopy.external.http import Request, Response
from openaudiocopy.external.musicbrainz.disc import attach_url, disc_id
from openaudiocopy.library.model import (
    AlbumMetadata,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)
from openaudiocopy.metadata.errors import (
    MetadataConfigurationError,
    SubmissionRefused,
    SubmissionRejected,
)
from openaudiocopy.metadata.models import SubmissionReceipt

EMAIL = "listener@example.org"
DISC_ID = "06019002"


def disc(*, data_track: bool = False) -> DiscLayout:
    tracks = [
        DiscTrack(1, SectorAddress(0), SectorAddress(15000)),
        DiscTrack(2, SectorAddress(15000), SectorAddress(30000)),
    ]
    if data_track:
        tracks.append(
            DiscTrack(
                3, SectorAddress(41400), SectorAddress(45000), kind=TrackKind.DATA
            )
        )
    return DiscLayout(
        media_id="audio",
        tracks=tuple(tracks),
        lead_out=SectorAddress(45000 if data_track else 30000),
    )


def album(**metadata: object) -> DiscRecord:
    values: dict[str, object] = {
        "title": "Open Water",
        "artist": "The Example Ensemble",
        "year": "2005",
        "genre": "Jazz",
        "category": "jazz",
    }
    values.update(metadata)
    return DiscRecord(
        metadata=AlbumMetadata(**values),  # type: ignore[arg-type]
        tracks=(
            TrackRecord(
                number=1,
                title="First Light",
                start=SectorAddress(0),
                duration=SectorCount(15000),
            ),
            TrackRecord(
                number=2,
                title="Small Hours",
                extended="Live take",
                start=SectorAddress(15000),
                duration=SectorCount(15000),
            ),
        ),
        lead_out=SectorAddress(30000),
    )


def retitled(
    record: DiscRecord, number: int, title: str, artist: str = ""
) -> DiscRecord:
    tracks = tuple(
        replace(track, title=title, artist=artist or track.artist)
        if track.number == number
        else track
        for track in record.tracks
    )
    return replace(record, tracks=tracks)


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        (album(category="pop"), "No music type selected"),
        (album(artist=""), "Incorrect CD artist name"),
        (album(artist="Unknown Artist"), "Incorrect CD artist name"),
        (album(artist="Generated stereo samples"), "Incorrect CD artist name"),
        (album(artist="One / Two"), "Incorrect CD artist name"),
        (album(title="Unknown Title"), "Incorrect CD title name"),
        (album(title="Audio disc"), "Incorrect CD title name"),
        (album(year="1066"), "Problems with disc year"),
        (album(year="soon"), "Problems with disc year"),
        (retitled(album(), 2, "Track 02"), "Incorrect 2. track title name"),
        (retitled(album(), 1, " "), "Incorrect 1. track title name"),
    ],
)
def test_information_gnudb_would_reject_is_refused_with_eacs_reason(
    record: DiscRecord, reason: str
) -> None:
    placeholders = frozenset(("Audio disc", "Generated stereo samples"))

    with pytest.raises(SubmissionRefused, match=f"^{reason}$"):
        check_record(record, placeholders=placeholders)


def test_a_slash_inside_an_artist_name_and_a_default_category_are_accepted() -> None:
    check_record(album(artist="AC/DC", category=None), placeholders=frozenset())


def test_the_record_follows_gnudbs_format_and_reads_back() -> None:
    record = retitled(album(various_artists=True, year="2005-06-01"), 1, "Intro", "Ann")
    record = replace(
        record, metadata=replace(record.metadata, extended="Notes\nwith\\escapes")
    )

    text = entry_text(record, disc(data_track=True), revision=3)
    lines = text.splitlines()

    assert lines[:8] == [
        "# xmcd",
        "#",
        "# Track frame offsets:",
        "#\t150",
        "#\t15150",
        "#\t41550",
        "#",
        "# Disc length: 602 seconds",
    ]
    assert "# Revision: 3" in lines
    assert any(line.startswith("# Submitted via: OpenAudioCopy ") for line in lines)
    keys = [line.partition("=")[0] for line in lines if not line.startswith("#")]
    assert keys == [
        "DISCID",
        "DTITLE",
        "DYEAR",
        "DGENRE",
        "TTITLE0",
        "TTITLE1",
        "TTITLE2",
        "EXTD",
        "EXTT0",
        "EXTT1",
        "EXTT2",
        "PLAYORDER",
    ]

    response = f"210 jazz {DISC_ID} CD database entry follows\n{text}.\n".encode()
    entry = read_entry(response, Match("jazz", DISC_ID, "", exact=True))
    assert entry is not None
    assert entry.revision == 3
    assert entry.fields["DTITLE"] == "The Example Ensemble / Open Water"
    assert entry.fields["DYEAR"] == "2005"
    assert entry.fields["TTITLE0"] == "Ann / Intro"
    assert entry.fields["TTITLE2"] == "Data"
    assert entry.fields["EXTD"] == "Notes\nwith\\escapes"
    assert entry.fields["EXTT1"] == "Live take"


def test_a_long_value_continues_on_lines_within_gnudbs_limit() -> None:
    notes = "é" * 600 + "\\" + "x" * 300
    record = replace(album(), metadata=replace(album().metadata, extended=notes))

    text = entry_text(record, disc(), revision=0)

    assert all(len(line) <= MAX_LINE_CHARS for line in text.splitlines())
    response = f"210 jazz {DISC_ID} CD database entry follows\n{text}.\n".encode()
    entry = read_entry(response, Match("jazz", DISC_ID, "", exact=True))
    assert entry is not None
    assert entry.fields["EXTD"] == notes


class Gnudb:
    """GNUDB's query, read and submit answers, with what was submitted."""

    def __init__(self, query: bytes, entry: bytes = b"", answer: bytes = b"") -> None:
        self.query, self.entry = query, entry
        self.answer = answer or b"200 OK, submission has been sent.\n"
        self.submissions: list[Request] = []

    def __call__(self, request: Request, cancel: CancellationToken) -> Response:
        if request.url == SUBMIT_ENDPOINT:
            self.submissions.append(request)
            return Response(200, self.answer)
        command = parse_qs(urlsplit(request.url).query)["cmd"][0]
        if command.startswith("cddb query "):
            return Response(200, self.query)
        return Response(200, self.entry)


def gnudb_entry(record: DiscRecord, identifier: str, revision: int) -> bytes:
    text = entry_text(record, disc(), revision=revision)
    return f"210 jazz {identifier} CD database entry follows\n{text}.\n".encode()


def submit(
    service: Gnudb, record: DiscRecord, tmp_path: Path, email: str = EMAIL
) -> SubmissionReceipt:
    provider = GnuDbProvider(ScriptedTransport(service).client(tmp_path), email)
    return provider.submit(disc(), record, CancellationToken())


def test_a_disc_new_to_gnudb_is_sent_as_revision_zero(tmp_path: Path) -> None:
    service = Gnudb(b"202 No match found\n")

    receipt = submit(service, album(), tmp_path)

    assert (receipt.record, receipt.revision) == (f"jazz/{DISC_ID}", 0)
    assert receipt.message == "OK, submission has been sent."
    [request] = service.submissions
    assert request.method == "POST"
    assert dict(request.headers) == {
        "Category": "jazz",
        "Discid": DISC_ID,
        "User-Email": EMAIL,
        "Submit-Mode": "submit",
        "Charset": "UTF-8",
    }
    body = request.body.decode("utf-8")
    assert body.startswith("# xmcd\n")
    assert f"DISCID={DISC_ID}\n" in body
    assert "# Revision: 0\n" in body


def test_a_changed_gnudb_record_is_sent_as_its_next_revision(tmp_path: Path) -> None:
    # GNUDB's own identifier for the record differs from the disc ID.
    original = album()
    service = Gnudb(
        b"210 Found exact matches, list follows\n"
        b"jazz 1000001e The Example Ensemble / Open Water\n.\n",
        gnudb_entry(original, "1000001e", revision=4),
    )
    edited = replace(
        retitled(original, 2, "Small Hours (Live)"),
        identifiers=(DiscIdentifier("gnudb", "jazz/1000001e"),),
    )

    receipt = submit(service, edited, tmp_path)

    assert receipt.revision == 5
    assert b"# Revision: 5\n" in service.submissions[0].body
    assert b"TTITLE1=Small Hours (Live)\n" in service.submissions[0].body


def test_information_equal_to_gnudbs_record_is_not_sent(tmp_path: Path) -> None:
    record = album()
    service = Gnudb(
        f"200 jazz {DISC_ID} The Example Ensemble / Open Water\n".encode(),
        gnudb_entry(record, DISC_ID, revision=0),
    )

    with pytest.raises(SubmissionRefused, match="already has this CD information"):
        submit(service, record, tmp_path)
    assert service.submissions == []


def test_gnudbs_refusal_is_reported(tmp_path: Path) -> None:
    service = Gnudb(
        b"202 No match found\n", answer=b"501 Invalid header information disc ID.\n"
    )

    with pytest.raises(SubmissionRejected, match="Invalid header information"):
        submit(service, album(), tmp_path)


def test_nothing_is_sent_without_a_contact_address_or_with_rejected_text(
    tmp_path: Path,
) -> None:
    service = Gnudb(b"202 No match found\n")

    with pytest.raises(MetadataConfigurationError, match="before submitting"):
        submit(service, album(), tmp_path, email="")
    with pytest.raises(SubmissionRefused, match="artist"):
        submit(service, album(artist=""), tmp_path)
    assert service.submissions == []


def test_request_accepts_only_gnudbs_submission_headers() -> None:
    with pytest.raises(ValueError, match="header"):
        Request(
            url=SUBMIT_ENDPOINT,
            method="POST",
            body=b"x",
            max_bytes=10,
            headers=(("Authorization", "x"),),
        )


def test_musicbrainz_attach_link_carries_the_disc_id_and_toc() -> None:
    layout = disc()

    url = attach_url(layout)

    query = parse_qs(urlsplit(url).query)
    assert url.startswith("https://musicbrainz.org/cdtoc/attach?")
    assert query == {
        "id": [disc_id(layout)],
        "tracks": ["2"],
        "toc": ["1 2 30150 150 15150"],
    }
