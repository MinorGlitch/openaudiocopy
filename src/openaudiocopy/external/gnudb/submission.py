"""GNUDB submissions: Exact Audio Copy's checks, the xmcd record and its request.

GNUDB has no test mode: every submission is accepted and checked later, and a
rejection is emailed to the submitter. Nothing here sends a request; the
provider does, and only when the user asked.
"""

import re
from importlib.metadata import version

from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.external.http import Request, Response, TransportError
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.metadata.errors import SubmissionRefused, SubmissionRejected

from .protocol import CATEGORIES, disc_toc

SUBMIT_ENDPOINT = "https://gnudb.gnudb.org/~cddb/submit.cgi"
# GNUDB's limit for a record line, and EAC's for a whole record.
MAX_LINE_CHARS = 256
MAX_ENTRY_BYTES = 64_000
# The disc artist and title EAC treats as not entered.
UNKNOWN_ARTISTS = frozenset(("", "unknown", "unknown artist"))
UNKNOWN_TITLES = frozenset(("", "unknown title"))
# The title of a data track, which has no title of its own in OAC.
DATA_TRACK_TITLE = "Data"


def submission_category(record: DiscRecord) -> str:
    # A disc nobody gave a category shows "misc", as in EAC.
    return record.metadata.category or "misc"


def check_record(record: DiscRecord, *, placeholders: frozenset[str]) -> None:
    """Refuse CD information GNUDB would reject or that nobody entered.

    The reasons are EAC's. placeholders are the texts OAC fills in for a disc
    without information, which are not the user's information either.
    """
    metadata = record.metadata
    artist = (metadata.artist or "").strip()
    title = (metadata.title or "").strip()

    if submission_category(record) not in CATEGORIES:
        raise SubmissionRefused("No music type selected")
    # EAC refuses any "/" in the artist. Only " / " separates the artist from
    # the title in a record, so an artist such as AC/DC can still be sent.
    if (
        artist.casefold() in UNKNOWN_ARTISTS
        or artist in placeholders
        or " / " in artist
    ):
        raise SubmissionRefused("Incorrect CD artist name")
    if title.casefold() in UNKNOWN_TITLES or title in placeholders:
        raise SubmissionRefused("Incorrect CD title name")
    if metadata.year and _year(metadata.year) is None:
        raise SubmissionRefused("Problems with disc year")

    for track in record.tracks:
        track_title = (track.title or "").strip()
        if not track_title or re.fullmatch(r"track ?[0-9]{1,2}", track_title.lower()):
            raise SubmissionRefused(f"Incorrect {track.number}. track title name")
        if metadata.various_artists and " / " in (track.artist or ""):
            raise SubmissionRefused(f"Incorrect {track.number}. track title name")


def _year(text: str) -> str | None:
    # A full release date gives its year; GNUDB wants the year alone.
    match = re.fullmatch(r"([0-9]{4})(?:-[0-9]{2}){0,2}", text.strip())
    if match is None or not 1600 <= int(match[1]) <= 9999:
        return None
    return match[1]


def entry_fields(record: DiscRecord, layout: DiscLayout) -> dict[str, str]:
    """The record's keywords in GNUDB's required order, with decoded values."""
    metadata = record.metadata
    artist = (metadata.artist or "").strip()
    if metadata.various_artists and not artist:
        artist = "Various"
    tracks = {track.number: track for track in record.tracks}

    fields = {
        "DISCID": f"{disc_toc(layout).identifier:08x}",
        "DTITLE": f"{artist} / {(metadata.title or '').strip()}",
        "DYEAR": _year(metadata.year or "") or "",
        "DGENRE": (metadata.genre or "").strip(),
    }
    extended = {}
    for index, source in enumerate(layout.tracks):
        track = tracks.get(source.number)
        if source.kind != TrackKind.AUDIO or track is None:
            title, notes = DATA_TRACK_TITLE, ""
        else:
            title = (track.title or "").strip()
            if metadata.various_artists and track.artist:
                title = f"{track.artist.strip()} / {title}"
            notes = track.extended or ""
        fields[f"TTITLE{index}"] = title
        extended[f"EXTT{index}"] = notes
    fields["EXTD"] = metadata.extended or ""
    fields.update(extended)
    fields["PLAYORDER"] = ""
    return fields


def same_fields(existing: dict[str, str], fields: dict[str, str]) -> bool:
    # A record may leave out keywords with no text.
    keys = existing.keys() | fields.keys()
    return all(existing.get(key, "") == fields.get(key, "") for key in keys)


def entry_text(record: DiscRecord, layout: DiscLayout, *, revision: int) -> str:
    toc = disc_toc(layout)
    lines = ["# xmcd", "#", "# Track frame offsets:"]
    lines.extend(f"#\t{offset}" for offset in toc.offsets)
    lines.extend(
        (
            "#",
            f"# Disc length: {toc.seconds} seconds",
            "#",
            f"# Revision: {revision}",
            f"# Submitted via: OpenAudioCopy {version('openaudiocopy')}",
            "#",
        )
    )
    for key, value in entry_fields(record, layout).items():
        lines.extend(_field_lines(key, value))

    text = "\n".join(lines) + "\n"
    if len(text.encode("utf-8")) > MAX_ENTRY_BYTES:
        raise SubmissionRefused("No valid CD")
    return text


def _field_lines(key: str, value: str) -> list[str]:
    encoded = (
        value.replace("\r", "")
        .replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    # A long value continues on further lines with the same keyword. Readers
    # join the lines before decoding, so an escape may be split between them.
    width = MAX_LINE_CHARS - len(key) - 1
    chunks = [encoded[start : start + width] for start in range(0, len(encoded), width)]
    return [f"{key}={chunk}" for chunk in chunks or [""]]


def submit_request(text: str, *, category: str, disc_id: str, email: str) -> Request:
    return Request(
        url=SUBMIT_ENDPOINT,
        method="POST",
        body=text.encode("utf-8"),
        max_bytes=4096,
        timeout=30.0,
        user_agent=f"OpenAudioCopy/{version('openaudiocopy')}",
        headers=(
            ("Category", category),
            ("Discid", disc_id),
            ("User-Email", email),
            ("Submit-Mode", "submit"),
            ("Charset", "UTF-8"),
        ),
    )


def submission_answer(response: Response) -> str:
    """GNUDB's message for an accepted submission; anything else raises."""
    if response.status not in (200, 500):
        raise TransportError(f"GNUDB returned HTTP {response.status}")
    lines = response.body.decode("utf-8", "replace").strip().splitlines()
    answer = re.fullmatch(r"([0-9]{3}) ?(.*)", lines[0].strip()) if lines else None
    if answer is None:
        raise TransportError("GNUDB's answer to the submission could not be read")

    message = answer[2].strip()[:300]
    if answer[1] != "200":
        raise SubmissionRejected(message or f"GNUDB answered {answer[1]}")
    return message
