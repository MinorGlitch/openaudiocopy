"""LRCLIB's lyrics search: one request per track, answered with candidates.

LRCLIB (lrclib.net) is an open lyrics database with a public JSON API. Its
search takes a track title and artist and returns matching records, each with
plain lyrics, timed lyrics, or neither for an instrumental.
"""

import json
import re
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.http import Request
from openaudiocopy.external.resources import FetchMode, ResourceClient

DEFAULT_SERVER = "https://lrclib.net"
SEARCH_PATH = "/api/search"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_CANDIDATES = 50
MAX_FIELD = 1024
MAX_LYRICS = 64 * 1024
# Lyrics change rarely; a week keeps repeated searches off the service.
CACHE_SECONDS = 7 * 86400


@dataclass(frozen=True, slots=True)
class LyricsCandidate:
    artist: str
    title: str
    album: str
    # Seconds, when the record states it.
    duration: float | None
    lyrics: str
    instrumental: bool


def search_text(text: str) -> str:
    """As in EAC, bracketed and parenthesised parts are left out of a search."""
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text)
    return " ".join(text.split())


def server_address(text: str) -> str:
    """A lyrics server is an http or https address, without a query."""
    address = text.strip().rstrip("/")
    parts = urlsplit(address)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("The lyrics search server must be an http or https address")
    if parts.query or parts.fragment or len(address) > 256:
        raise ValueError("The lyrics search server must be a plain address")
    return address


def _text(item: dict[str, object], key: str, limit: int = MAX_FIELD) -> str:
    value = item.get(key)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"LRCLIB returned an invalid {key}")
    return value


_TIMESTAMP = re.compile(r"^\s*(?:\[\d+:\d+(?:[.:]\d+)?\])+\s?", re.MULTILINE)


def _plain(synced: str) -> str:
    """Timed lyrics without their timestamps, for a record with no plain text."""
    return _TIMESTAMP.sub("", synced).strip()


def parse_search(body: bytes) -> tuple[LyricsCandidate, ...]:
    try:
        items = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("LRCLIB returned invalid JSON") from error
    if not isinstance(items, list):
        raise ValueError("LRCLIB returned an unexpected answer")

    candidates = []
    for item in items[:MAX_CANDIDATES]:
        if not isinstance(item, dict):
            raise ValueError("LRCLIB returned an unexpected record")
        duration = item.get("duration")
        if duration is not None and (
            isinstance(duration, bool)
            or not isinstance(duration, int | float)
            or not 0 <= duration < 100 * 3600
        ):
            raise ValueError("LRCLIB returned an invalid duration")
        instrumental = item.get("instrumental", False)
        if not isinstance(instrumental, bool):
            raise ValueError("LRCLIB returned an invalid instrumental flag")

        lyrics = _text(item, "plainLyrics", MAX_LYRICS).strip()
        if not lyrics:
            lyrics = _plain(_text(item, "syncedLyrics", MAX_LYRICS))
        candidates.append(
            LyricsCandidate(
                artist=_text(item, "artistName"),
                title=_text(item, "trackName"),
                album=_text(item, "albumName"),
                duration=None if duration is None else float(duration),
                lyrics=lyrics,
                instrumental=instrumental,
            )
        )
    return tuple(candidates)


def search_url(server: str, artist: str, title: str) -> str:
    arguments = {"track_name": search_text(title)}
    artist = search_text(artist)
    if artist:
        arguments["artist_name"] = artist
    return f"{server_address(server)}{SEARCH_PATH}?{urlencode(arguments)}"


class LrclibSearch:
    def __init__(self, client: ResourceClient, server: str = DEFAULT_SERVER) -> None:
        self.client = client
        self.server = server_address(server)

    def request(self, artist: str, title: str) -> Request:
        return Request(
            url=search_url(self.server, artist, title),
            max_bytes=MAX_RESPONSE_BYTES,
            # LRCLIB asks clients to keep their request rate modest.
            minimum_interval=0.5,
        )

    def search(
        self,
        artist: str,
        title: str,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
    ) -> tuple[LyricsCandidate, ...]:
        if not search_text(title):
            raise ValueError("Enter a title to search for")
        resource = self.client.get(
            "lrclib-search",
            self.request(artist, title),
            cancel,
            mode=mode,
            validate=parse_search,
            ttl=CACHE_SECONDS,
        )
        if resource.response.status == 404:
            return ()
        return parse_search(resource.response.body)
