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
    arguments: str
    lossless: bool


TEMPLATES = (
    EncoderTemplate(
        key="lame",
        name="LAME MP3 Encoder",
        extension="mp3",
        arguments=(
            "-V 2 --add-id3v2 --pad-id3v2 --ignore-tag-errors "
            '--tt "%title%" --ta "%artist%" --tl "%albumtitle%" --ty "%year%" '
            '--tn "%tracknr%/%numtracks%" --tg "%genre%" '
            '--tv "TPE2=%albumartist%" --tv "TPOS=%cdnumber%/%totalcds%" '
            '%hascover%--ti "%coverfile%"%hascover% %source% %dest%'
        ),
        lossless=False,
    ),
    EncoderTemplate(
        key="oggenc",
        name="Ogg Vorbis Encoder (oggenc)",
        extension="ogg",
        arguments=(
            '-q 6 -t "%title%" -a "%artist%" -l "%albumtitle%" -d "%year%" '
            '-N "%tracknr%" -G "%genre%" -c "ALBUMARTIST=%albumartist%" '
            '-c "DISCNUMBER=%cdnumber%" -o %dest% %source%'
        ),
        lossless=False,
    ),
    EncoderTemplate(
        key="opusenc",
        name="Opus Encoder (opusenc)",
        extension="opus",
        arguments=(
            '--bitrate 160 --title "%title%" --artist "%artist%" '
            '--album "%albumtitle%" --date "%year%" --tracknumber "%tracknr%" '
            '--genre "%genre%" --comment "ALBUMARTIST=%albumartist%" '
            '%hascover%--picture "%coverfile%"%hascover% %source% %dest%'
        ),
        lossless=False,
    ),
    EncoderTemplate(
        key="flac",
        name="FLAC Encoder",
        extension="flac",
        arguments=(
            '-8 --verify -T "TITLE=%title%" -T "ARTIST=%artist%" '
            '-T "ALBUM=%albumtitle%" -T "DATE=%year%" -T "TRACKNUMBER=%tracknr%" '
            '-T "GENRE=%genre%" -T "ALBUMARTIST=%albumartist%" '
            '%hascover%--picture="%coverfile%"%hascover% -o %dest% %source%'
        ),
        lossless=True,
    ),
    EncoderTemplate(
        key="wavpack",
        name="WavPack Encoder",
        extension="wv",
        arguments=(
            '-hh -m -w "Title=%title%" -w "Artist=%artist%" '
            '-w "Album=%albumtitle%" -w "Year=%year%" -w "Track=%tracknr%" '
            '-w "Genre=%genre%" -w "Album Artist=%albumartist%" '
            "%source% %dest%"
        ),
        lossless=True,
    ),
    EncoderTemplate(
        key="mac",
        name="Monkey's Audio Encoder",
        extension="ape",
        arguments=(
            "%source% %dest% -c4000 "
            '-t "Title=%title%|Artist=%artist%|Album=%albumtitle%|Year=%year%'
            '|Track=%tracknr%|Genre=%genre%|Album Artist=%albumartist%"'
        ),
        lossless=True,
    ),
    EncoderTemplate(
        key="qaac",
        name="Apple AAC Encoder (qaac)",
        extension="m4a",
        arguments=(
            '--tvbr 91 --title "%title%" --artist "%artist%" '
            '--album "%albumtitle%" --date "%year%" '
            '--track "%tracknr%/%numtracks%" --genre "%genre%" '
            '--band "%albumartist%" %hascover%--artwork "%coverfile%"%hascover% '
            "-o %dest% %source%"
        ),
        lossless=False,
    ),
    EncoderTemplate(
        key="fdkaac",
        name="Fraunhofer AAC Encoder (fdkaac)",
        extension="m4a",
        arguments=(
            '-m 5 --title "%title%" --artist "%artist%" --album "%albumtitle%" '
            '--date "%year%" --track "%tracknr%/%numtracks%" --genre "%genre%" '
            '--album-artist "%albumartist%" -o %dest% %source%'
        ),
        lossless=False,
    ),
    EncoderTemplate(
        key="mpcenc",
        name="Musepack Encoder (mpcenc)",
        extension="mpc",
        arguments=(
            '--quality 6 --title "%title%" --artist "%artist%" '
            '--album "%albumtitle%" --year "%year%" --track "%tracknr%" '
            '--genre "%genre%" %source% %dest%'
        ),
        lossless=False,
    ),
    EncoderTemplate(
        key="tak",
        name="TAK Encoder (Takc)",
        extension="tak",
        arguments="-e -p4m -overwrite %source% %dest%",
        lossless=True,
    ),
    EncoderTemplate(
        key="user",
        name="User Defined Encoder",
        extension="",
        arguments="%source% %dest%",
        lossless=False,
    ),
)

USER_DEFINED = TEMPLATES[-1]


def template_for(key: str) -> EncoderTemplate:
    for template in TEMPLATES:
        if template.key == key:
            return template
    return USER_DEFINED
