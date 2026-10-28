"""Build binary MMC current-position responses at the transport boundary."""


def position_response(
    absolute: int = 900,
    relative: int = 45,
    *,
    track: int = 12,
    index: int = 1,
    status: int = 0x11,
) -> bytes:
    return (
        bytes((0, status, 0, 12, 1, 0x10, track, index))
        + absolute.to_bytes(4, "big", signed=True)
        + relative.to_bytes(4, "big", signed=True)
    )
