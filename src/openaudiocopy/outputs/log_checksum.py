"""EAC-compatible report checksum; it does not identify the report's writer."""

from ._rijndael256 import encrypt_block, expand_key

# Fixed key used by the EAC-compatible log checksum format.
_ROUND_KEYS = expand_key(
    bytes.fromhex("9378716cf13e4265ae55338e940b376184da389e50647726b35f6f341ee3efd9")
)
_IGNORED = str.maketrans("", "", "\r\n\ufeff\ufffe")


def checksum(text: str) -> str:
    """Match GDIGetImageSize's NUL-terminated UTF-16 input and 32-byte result."""
    text = text.partition("\0")[0].translate(_IGNORED)
    data = text.encode("utf-16-le", errors="surrogatepass")
    state = bytes(32)
    for start in range(0, len(data), 32):
        block = data[start : start + 32].ljust(32, b"\0")
        combined = bytes(a ^ b for a, b in zip(state, block, strict=True))
        state = encrypt_block(combined, _ROUND_KEYS)
    return state.hex().upper()


def append_checksum(text: str) -> str:
    """Finish one report; file encoding and multi-report separators stay external."""
    if "\0" in text:
        raise ValueError("A checksummed extraction report cannot contain NUL")

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.endswith("\n"):
        text += "\n"
    return text + f"\n==== Log checksum {checksum(text)} ====\n"
