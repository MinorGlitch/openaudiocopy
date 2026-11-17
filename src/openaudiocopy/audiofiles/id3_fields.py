"""Common native field names used when reading, encoding and editing ID3 tags."""

TEXT_FRAMES = {
    "TITLE": "TIT2",
    "ALBUM": "TALB",
    "ARTIST": "TPE1",
    "ALBUMARTIST": "TPE2",
    "COMPOSER": "TCOM",
    "GENRE": "TCON",
    "DATE": "TDRC",
    "TRACKNUMBER": "TRCK",
    "DISCNUMBER": "TPOS",
    "ISRC": "TSRC",
    "COPYRIGHT": "TCOP",
    "BPM": "TBPM",
    "CONDUCTOR": "TPE3",
    "LYRICIST": "TEXT",
    "LANGUAGE": "TLAN",
}
FRAME_FIELDS = {value: key for key, value in TEXT_FRAMES.items()}
