"""Help → Internet Links: the OpenAudioCopy website and the services and
encoders OpenAudioCopy uses."""

from dataclasses import dataclass

from openaudiocopy.ui.help_pages import SITE


@dataclass(frozen=True, slots=True)
class InternetLink:
    command: str
    text: str
    url: str


INTERNET_LINKS = (
    InternetLink("link_website", "&OpenAudioCopy Website", f"{SITE}/"),
    InternetLink("link_manual", "&Manual", f"{SITE}/docs/"),
    InternetLink("link_reference", "&Window Reference", f"{SITE}/reference/"),
    InternetLink("link_download", "&Download", f"{SITE}/download/"),
    InternetLink("link_releases", "&Releases", f"{SITE}/releases/"),
    InternetLink(
        "link_development", "Development &Status", f"{SITE}/project/development/"
    ),
    InternetLink("link_accuraterip", "&AccurateRip", "https://www.accuraterip.com/"),
    InternetLink(
        "link_ctdb", "&CUETools Database", "https://cue.tools/wiki/CUETools_Database"
    ),
    InternetLink("link_musicbrainz", "Music&Brainz", "https://musicbrainz.org/"),
    InternetLink("link_gnudb", "&GNUDB", "https://gnudb.org/"),
    InternetLink("link_lrclib", "&LRCLIB Lyrics", "https://lrclib.net/"),
    InternetLink("link_lame", "&LAME Encoder", "https://lame.sourceforge.io/"),
    InternetLink("link_flac", "&FLAC Lossless Encoder", "https://xiph.org/flac/"),
    InternetLink("link_opus", "O&pus Encoder", "https://opus-codec.org/"),
)
