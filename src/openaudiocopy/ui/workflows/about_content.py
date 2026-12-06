"""About-window copy. Sources are listed in docs/ACKNOWLEDGEMENTS.md."""

type Sections = tuple[tuple[str, tuple[str, ...]], ...]


ABOUT_SECTIONS: Sections = (
    (
        "Based on Exact Audio Copy",
        (
            "OpenAudioCopy is a free, cross-platform reimplementation of "
            '<a href="https://www.exactaudiocopy.de/">Exact Audio Copy</a> '
            "for macOS, Windows and Linux.",
            "Special thanks to EAC's creator, Andre Wiethoff, whose work on "
            "CD extraction is the basis of this project. EAC's interface, "
            "workflows and algorithms shaped OpenAudioCopy.",
        ),
    ),
    (
        "License",
        (
            "You may use, share and modify OpenAudioCopy under the GNU General "
            "Public License, version 3. It comes without warranty. "
            "See View License for the full terms.",
        ),
    ),
)

CREDIT_SECTIONS: Sections = (
    (
        "CD extraction projects",
        (
            "Thanks to the authors and contributors of these projects, whose "
            "work guided OpenAudioCopy's development.",
            '<a href="https://www.xiph.org/paranoia/">cdparanoia</a> and '
            '<a href="https://github.com/libcdio/libcdio-paranoia">'
            "libcdio-paranoia</a>: drive cache experiments.",
            '<a href="https://github.com/libcdio/libcdio">libcdio</a>: '
            "CD-drive access and drive error handling.",
            '<a href="https://github.com/gchudov/cuetools.net">CUETools '
            "and CUERipper</a>: AccurateRip and CTDB verification, audio repair, "
            "Windows drive access, and Test &amp; Copy.",
            '<a href="https://github.com/cdrdao/cdrdao">cdrdao</a>: '
            "track positions, gaps and indices.",
            '<a href="https://github.com/whipper-team/whipper">Whipper</a>: '
            "Test/Copy comparisons and temporary audio file handling.",
            '<a href="https://github.com/tuffy/python-audio-tools">'
            "Python Audio Tools</a>: AccurateRip checksum matching.",
        ),
    ),
    (
        "Libraries and tools",
        (
            '<a href="https://www.python.org/">Python</a> and '
            '<a href="https://doc.qt.io/qtforpython-6/">Qt for Python</a>: '
            "the application, desktop interface and audio playback.",
            '<a href="https://github.com/xiph/flac">FLAC</a>: '
            "lossless audio encoding and decoding.",
            '<a href="https://lame.sourceforge.io/">LAME</a> and '
            '<a href="https://www.mpg123.de/">mpg123</a>: '
            "MP3 encoding and decoding.",
            '<a href="https://opus-codec.org/">Opus</a>, opusfile, libopusenc, '
            'opus-tools and <a href="https://xiph.org/ogg/">libogg</a>: '
            "Opus encoding and decoding.",
            '<a href="https://github.com/nu774/qaac">refalac</a> with '
            "Apple's ALAC codec: Apple Lossless encoding.",
            '<a href="https://dev.lovelyhq.com/libburnia/web/wiki/Libburn">'
            "libburn</a>: CD writing on Linux.",
            '<a href="https://github.com/jiixyj/libebur128">libebur128</a>, '
            '<a href="https://github.com/mborgerding/kissfft">KISS FFT</a> and '
            '<a href="https://github.com/nlohmann/json">JSON for Modern C++</a>: '
            "loudness measurement, spectral analysis and the disc writer's "
            "data exchange.",
            '<a href="https://github.com/boykopovar/sqlce">SQL CE reader</a> '
            "by boykopovar: EAC library import, with fixes maintained by "
            "OpenAudioCopy.",
            '<a href="https://www.python-httpx.org/">HTTPX</a>, '
            '<a href="https://python-pillow.org/">Pillow</a> and '
            '<a href="https://github.com/giampaolo/psutil">psutil</a>: '
            "downloads, cover artwork and process management.",
            '<a href="https://www.sqlite.org/">SQLite</a>, '
            '<a href="https://github.com/pybind/pybind11">pybind11</a> and '
            '<a href="https://github.com/pypa/packaging">packaging</a>: '
            "the disc database, connecting audio processing to Python, and "
            "component license information.",
            "Third-party components retain their own licenses. "
            "See Third-party Notices for details.",
        ),
    ),
    (
        "Online services",
        (
            '<a href="https://www.accuraterip.com/">AccurateRip</a> and '
            '<a href="https://cue.tools/wiki/CUETools_Database">CUETools DB</a> '
            "provide verification results contributed by other listeners. "
            "CUETools DB also provides audio repair data.",
            '<a href="https://musicbrainz.org/">MusicBrainz</a> and '
            '<a href="https://coverartarchive.org/">Cover Art Archive</a>: '
            "album information and cover artwork.",
        ),
    ),
    (
        "Test resources",
        (
            '<a href="https://github.com/metabrainz/libdiscid">libdiscid</a> and '
            '<a href="https://github.com/metabrainz/python-discid">python-discid'
            "</a>: MusicBrainz disc identification test cases.",
            '<a href="https://github.com/puddly/eac_logsigner">'
            "puddly/eac_logsigner</a>: log checksum comparisons. "
            '<a href="https://github.com/Nirzak/eac-logchecker">'
            "Nirzak/eac-logchecker</a>: original EAC test logs.",
        ),
    ),
)
