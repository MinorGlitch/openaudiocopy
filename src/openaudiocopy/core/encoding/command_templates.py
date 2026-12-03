"""Starting command lines for common encoders, like EAC's parameter schemes.

Choosing one fills in the extension and arguments; both stay editable. The
arguments pass the usual tags through placeholders, since OAC does not tag a
command encoder's files itself.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class EncoderTemplate:
    key: str
    name: str
    extension: str
    # Quality and mode options; a built-in preset copied as a command-line
    # encoder puts its own options here.
    options: str
    # Tags and artwork through placeholders, then the input and output files.
    tags: str
    files: str
    lossless: bool

    @property
    def arguments(self) -> str:
        return " ".join(part for part in (self.options, self.tags, self.files) if part)


TEMPLATES = (
    EncoderTemplate(
        key="lame",
        name="LAME MP3 Encoder",
        extension="mp3",
        options="-V 2",
        tags=(
            "--add-id3v2 --pad-id3v2 --ignore-tag-errors "
            '--tt "%title%" --ta "%artist%" --tl "%albumtitle%" --ty "%year%" '
            '--tn "%tracknr%/%numtracks%" --tg "%genre%" '
            '--tv "TPE2=%albumartist%" --tv "TPOS=%cdnumber%/%totalcds%" '
            '%hascover%--ti "%coverfile%"%hascover%'
        ),
        files="%source% %dest%",
        lossless=False,
    ),
    EncoderTemplate(
        key="oggenc",
        name="Ogg Vorbis Encoder (oggenc)",
        extension="ogg",
        options="-q 6",
        tags=(
            '-t "%title%" -a "%artist%" -l "%albumtitle%" -d "%year%" '
            '-N "%tracknr%" -G "%genre%" -c "ALBUMARTIST=%albumartist%" '
            '-c "DISCNUMBER=%cdnumber%"'
        ),
        files="-o %dest% %source%",
        lossless=False,
    ),
    EncoderTemplate(
        key="opusenc",
        name="Opus Encoder (opusenc)",
        extension="opus",
        options="--bitrate 160",
        tags=(
            '--title "%title%" --artist "%artist%" --album "%albumtitle%" '
            '--date "%year%" --tracknumber "%tracknr%" --genre "%genre%" '
            '--comment "ALBUMARTIST=%albumartist%" '
            '%hascover%--picture "%coverfile%"%hascover%'
        ),
        files="%source% %dest%",
        lossless=False,
    ),
    EncoderTemplate(
        key="flac",
        name="FLAC Encoder",
        extension="flac",
        options="-8 --verify",
        tags=(
            '-T "TITLE=%title%" -T "ARTIST=%artist%" -T "ALBUM=%albumtitle%" '
            '-T "DATE=%year%" -T "TRACKNUMBER=%tracknr%" -T "GENRE=%genre%" '
            '-T "ALBUMARTIST=%albumartist%" '
            '%hascover%--picture="%coverfile%"%hascover%'
        ),
        files="-o %dest% %source%",
        lossless=True,
    ),
    EncoderTemplate(
        key="wavpack",
        name="WavPack Encoder",
        extension="wv",
        options="-hh -m",
        tags=(
            '-w "Title=%title%" -w "Artist=%artist%" -w "Album=%albumtitle%" '
            '-w "Year=%year%" -w "Track=%tracknr%" -w "Genre=%genre%" '
            '-w "Album Artist=%albumartist%"'
        ),
        files="%source% %dest%",
        lossless=True,
    ),
    EncoderTemplate(
        key="mac",
        name="Monkey's Audio Encoder",
        extension="ape",
        # Monkey's Audio takes its files first.
        options="",
        tags="",
        files=(
            "%source% %dest% -c4000 "
            '-t "Title=%title%|Artist=%artist%|Album=%albumtitle%|Year=%year%'
            '|Track=%tracknr%|Genre=%genre%|Album Artist=%albumartist%"'
        ),
        lossless=True,
    ),
    EncoderTemplate(
        key="refalac",
        name="Apple Lossless Encoder (refalac)",
        extension="m4a",
        options="",
        tags=(
            '--title "%title%" --artist "%artist%" --album "%albumtitle%" '
            '--date "%year%" --track "%tracknr%/%numtracks%" --genre "%genre%" '
            '--band "%albumartist%" %hascover%--artwork "%coverfile%"%hascover%'
        ),
        files="-o %dest% %source%",
        lossless=True,
    ),
    EncoderTemplate(
        key="qaac",
        name="Apple AAC Encoder (qaac)",
        extension="m4a",
        options="--tvbr 91",
        tags=(
            '--title "%title%" --artist "%artist%" --album "%albumtitle%" '
            '--date "%year%" --track "%tracknr%/%numtracks%" --genre "%genre%" '
            '--band "%albumartist%" %hascover%--artwork "%coverfile%"%hascover%'
        ),
        files="-o %dest% %source%",
        lossless=False,
    ),
    EncoderTemplate(
        key="fdkaac",
        name="Fraunhofer AAC Encoder (fdkaac)",
        extension="m4a",
        options="-m 5",
        tags=(
            '--title "%title%" --artist "%artist%" --album "%albumtitle%" '
            '--date "%year%" --track "%tracknr%/%numtracks%" --genre "%genre%" '
            '--album-artist "%albumartist%"'
        ),
        files="-o %dest% %source%",
        lossless=False,
    ),
    EncoderTemplate(
        key="mpcenc",
        name="Musepack Encoder (mpcenc)",
        extension="mpc",
        options="--quality 6",
        tags=(
            '--title "%title%" --artist "%artist%" --album "%albumtitle%" '
            '--year "%year%" --track "%tracknr%" --genre "%genre%"'
        ),
        files="%source% %dest%",
        lossless=False,
    ),
    EncoderTemplate(
        key="tak",
        name="TAK Encoder (Takc)",
        extension="tak",
        options="-e -p4m -overwrite",
        tags="",
        files="%source% %dest%",
        lossless=True,
    ),
    EncoderTemplate(
        key="user",
        name="User Defined Encoder",
        extension="",
        options="",
        tags="",
        files="%source% %dest%",
        lossless=False,
    ),
)

# The template a built-in preset becomes when copied as a command-line
# encoder, by the preset's codec.
CODEC_TEMPLATES = {"flac": "flac", "mp3": "lame", "alac": "refalac", "opus": "opusenc"}

USER_DEFINED = TEMPLATES[-1]


def template_for(key: str) -> EncoderTemplate:
    for template in TEMPLATES:
        if template.key == key:
            return template
    return USER_DEFINED
