"""Decode the READ CD and READ CD MSF commands that emulated drives receive."""

READ_CD_OPCODE = 0xBE
READ_CD_MSF_OPCODE = 0xB9


def read_cd_range(cdb: bytes) -> tuple[int, int]:
    """The first sector and sector count of a READ CD or READ CD MSF command.

    READ CD carries a signed address; READ CD MSF carries start and end times
    counted from 00:00:00 at sector -150, the end not included.
    """
    if cdb[0] == READ_CD_OPCODE:
        start = int.from_bytes(cdb[2:6], "big", signed=True)
        return start, int.from_bytes(cdb[6:9], "big")

    assert cdb[0] == READ_CD_MSF_OPCODE, f"not a READ CD command: {cdb.hex()}"
    start = _sector(*cdb[3:6])
    return start, _sector(*cdb[6:9]) - start


def _sector(minute: int, second: int, frame: int) -> int:
    return (minute * 60 + second) * 75 + frame - 150
