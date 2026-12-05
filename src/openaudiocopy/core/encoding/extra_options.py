"""The user's own options for a bundled encoder, added after OAC's.

OAC still decodes and checks the file, so an option that changes the audio
shows up as a failed check. Options OAC needs for itself are refused here:
the raw input format, the files, decoding modes, the tags and artwork OAC
writes, and the settings the preset's own controls choose.
"""

# Options OAC sets, by codec. A refused option is matched as typed and as
# "--option=value".
RESERVED = {
    "flac": (
        "-o",
        "--output-name",
        "--output-prefix",
        "-c",
        "--stdout",
        "-d",
        "--decode",
        "-t",
        "--test",
        "-a",
        "--analyze",
        "--delete-input-file",
        "--keep-foreign-metadata",
        "--keep-foreign-metadata-if-present",
        "--force-raw-format",
        "--force-aiff-format",
        "--force-rf64-format",
        "--force-wave64-format",
        "--endian",
        "--sign",
        "--channels",
        "--bps",
        "--sample-rate",
        "-T",
        "--tag",
        "--tag-from-file",
        "--picture",
        "-S",
        "--seekpoint",
        "--replay-gain",
        "--cuesheet",
        "-0",
        "-1",
        "-2",
        "-3",
        "-4",
        "-5",
        "-6",
        "-7",
        "-8",
        "--best",
        "--fast",
        "--compression-level-0",
        "--compression-level-1",
        "--compression-level-2",
        "--compression-level-3",
        "--compression-level-4",
        "--compression-level-5",
        "--compression-level-6",
        "--compression-level-7",
        "--compression-level-8",
    ),
    "mp3": (
        "-a",
        "-m",
        "-q",
        "-h",
        "-f",
        "-p",
        "--decode",
        "-r",
        "-s",
        "--bitwidth",
        "--signed",
        "--unsigned",
        "--little-endian",
        "--big-endian",
        "-x",
        "--resample",
        "-t",
        "-b",
        "-B",
        "-V",
        "--cbr",
        "--abr",
        "--vbr-new",
        "--vbr-old",
        "--preset",
        "--replaygain-fast",
        "--replaygain-accurate",
        "--tt",
        "--ta",
        "--tl",
        "--ty",
        "--tc",
        "--tn",
        "--tg",
        "--ti",
        "--tv",
        "--add-id3v2",
        "--id3v1-only",
        "--id3v2-only",
        "--id3v2-latin1",
        "--id3v2-utf16",
        "--space-id3v1",
        "--pad-id3v2",
        "--pad-id3v2-size",
        "--ignore-tag-errors",
        "--genre-list",
        "--nogap",
        "--nogapout",
        "--nogaptags",
    ),
    "alac": (
        "-o",
        "-d",
        "-D",
        "--decode",
        "--raw",
        "--raw-format",
        "--raw-rate",
        "--raw-channels",
        "--concat",
        "--fname-format",
        "--fname-from-tag",
        "--title",
        "--artist",
        "--band",
        "--album",
        "--grouping",
        "--composer",
        "--comment",
        "--genre",
        "--date",
        "--track",
        "--disk",
        "--compilation",
        "--lyrics",
        "--artwork",
        "--artwork-size",
        "--copy-artwork",
        "--tag",
        "--tag-from-file",
        "--long-tag",
        "--chapter",
    ),
    "opus": (
        "--raw",
        "--raw-bits",
        "--raw-rate",
        "--raw-chan",
        "--raw-endianness",
        "--ignorelength",
        "--bitrate",
        "--vbr",
        "--cvbr",
        "--hard-cbr",
        "--comp",
        "--save-range",
        "--title",
        "--artist",
        "--album",
        "--tracknumber",
        "--date",
        "--genre",
        "--comment",
        "--picture",
        "--padding",
    ),
}


def split_options(text: str) -> tuple[str, ...]:
    """Split typed options into arguments; double quotes group, as in a shell."""
    if "\0" in text or len(text) > 1024:
        raise ValueError("The additional options are too long")
    arguments: list[str] = []
    current: list[str] = []
    started = quoted = False
    for character in text:
        if character == '"':
            quoted = not quoted
            started = True
        elif character.isspace() and not quoted:
            if started:
                arguments.append("".join(current))
            current, started = [], False
        else:
            current.append(character)
            started = True
    if quoted:
        raise ValueError("The additional options have an unclosed double quote")
    if started:
        arguments.append("".join(current))
    return tuple(arguments)


def check_extra_options(codec: str, text: str) -> tuple[str, ...]:
    """The options as arguments; refuses options OAC sets for this encoder."""
    arguments = split_options(text)
    if not arguments:
        return ()
    reserved = RESERVED.get(codec)
    if reserved is None:
        raise ValueError("This preset takes no additional command-line options")
    for argument in arguments:
        name = argument.split("=", 1)[0]
        if name in reserved:
            raise ValueError(
                f"{name} is set by OpenAudioCopy for this preset. Use the "
                "preset's own controls, or copy it as a command-line encoder."
            )
    return arguments
