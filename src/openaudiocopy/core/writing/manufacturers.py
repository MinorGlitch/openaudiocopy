"""CD-R and CD-RW manufacturers, named from the ATIP lead-in start time.

Each disc records its manufacturer as the start time of its lead-in. The table
comes from libburn 1.5.8 (libburn/util.c, burn_guess_cd_manufacturer),
Copyright (c) 2006 - 2013 Thomas Schmitt, provided under GPL version 2 or
later, and is used here under GPL version 3. See docs/ACKNOWLEDGEMENTS.md.
"""

import re

# Lead-in minute, second and frame, then the manufacturer. A frame ending in
# zero also matches the nine frames after it, as libburn matches them.
CD_MANUFACTURERS: tuple[tuple[int, int, int, str], ...] = (
    (96, 40, 0, "SKC"),
    (96, 43, 30, "Ritek Corp"),
    (97, 10, 0, "TDK / Ritek"),
    (97, 15, 0, "TDK Corporation"),
    (97, 15, 10, "Ritek Corp"),
    (97, 15, 20, "Mitsubishi Chemical Corporation"),
    (97, 15, 30, "Nan-Ya Plastics Corporation"),
    (97, 15, 50, "Delphi"),
    (97, 16, 20, "Shenzhen SG&SAST"),
    (97, 17, 0, "Moser Baer India Limited"),
    (97, 17, 10, "SKY media Manufacturing SA"),
    (97, 18, 10, "Wing"),
    (97, 18, 20, "DDT"),
    (97, 22, 60, "Daxon Technology Inc. / Acer"),
    (97, 24, 0, "Taiyo Yuden Company Limited"),
    (97, 24, 10, "Sony Corporation"),
    (97, 24, 20, "Computer Support Italcard s.r.l"),
    (97, 24, 30, "Unitech Japan Inc."),
    (97, 25, 0, "MPO, France"),
    (97, 25, 20, "Hitachi Maxell Ltd."),
    (97, 25, 30, "Infodisc Technology Co,Ltd."),
    (97, 25, 60, "Xcitec"),
    (97, 26, 0, "Fornet International Pte Ltd"),
    (97, 26, 10, "Postech Corporation"),
    (97, 26, 20, "SKC Co Ltd."),
    (97, 26, 40, "Fuji Photo Film Co,Ltd."),
    (97, 26, 50, "Lead Data Inc."),
    (97, 26, 60, "CMC Magnetics Corporation"),
    (97, 27, 0, "Ricoh Company Limited"),
    (97, 27, 10, "Plasmon Data Systems Ltd"),
    (97, 27, 20, "Princo Corporation"),
    (97, 27, 30, "Pioneer"),
    (97, 27, 40, "Eastman Kodak Company"),
    (97, 27, 50, "Mitsui Chemicals Inc."),
    (97, 27, 60, "Ricoh Company Limited"),
    (97, 28, 10, "Gigastorage Corporation"),
    (97, 28, 20, "Multi Media Masters&Machinary SA"),
    (97, 31, 0, "Ritek Corp"),
    (97, 31, 30, "Grand Advance Technology Sdn. Bhd."),
    (97, 32, 0, "TDK Corporation"),
    (97, 32, 10, "Prodisc Technology Inc."),
    (97, 34, 20, "Mitsubishi Chemical Corporation"),
    (97, 48, 50, "Mitsui Chemicals Inc."),
    (97, 49, 0, "TDK Corporation"),
)

ATIP_TIME = re.compile(r"(\d\d):(\d\d):(\d\d)")


def cd_manufacturer(atip_lead_in: str) -> str:
    """The manufacturer for an ATIP lead-in such as "97:24:01", or ""."""
    match = ATIP_TIME.fullmatch(atip_lead_in)
    if match is None:
        return ""
    minute, second, frame = (int(value) for value in match.groups())
    tens = frame - frame % 10
    for known_minute, known_second, known_frame, name in CD_MANUFACTURERS:
        if (minute, second) == (known_minute, known_second) and known_frame in (
            frame,
            tens,
        ):
            return name
    return ""
